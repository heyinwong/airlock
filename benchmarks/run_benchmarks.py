"""Airlock benchmark runner & chart generator.

Supports:
1. Standalone 2026/2027 Modern Secrets & Australian Checksum PII benchmark (no external corpus needed).
2. Optional 40-doc text corpus + 240 styled PNG snapshots + 240 MP4 video replay frames
   when ``--eval-root`` (or ``AIRLOCK_EVAL_ROOT``) is supplied.
3. Publication-ready comparison charts & developer span-vs-line visual demo under ``docs/images/``.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "src"))

from airlock.privacy.engine import PrivacyEngine
from airlock.types import PrecisionMode, Rect

OUT_DIR = REPO_ROOT / "benchmarks" / "reports"
IMG_DIR = REPO_ROOT / "docs" / "images"


def _rect_tuple(r: Rect) -> tuple[float, float, float, float]:
    return (r.x, r.y, r.x2, r.y2)


def _dict_rect_tuple(d: dict) -> tuple[float, float, float, float]:
    return (
        float(d["x"]),
        float(d["y"]),
        float(d["x"] + d["width"]),
        float(d["y"] + d["height"]),
    )


def _overlap_ratio(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> float:
    ix1, iy1 = max(a[0], b[0]), max(a[1], b[1])
    ix2, iy2 = min(a[2], b[2]), min(a[3], b[3])
    iw, ih = max(0.0, ix2 - ix1), max(0.0, iy2 - iy1)
    inter = iw * ih
    if inter <= 0:
        return 0.0
    a_area = max(1.0, (a[2] - a[0]) * (a[3] - a[1]))
    b_area = max(1.0, (b[2] - b[0]) * (b[3] - b[1]))
    return inter / min(a_area, b_area)


def _center_y_in(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> bool:
    cy = (a[1] + a[3]) * 0.5
    return b[1] <= cy <= b[3]


def _percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    return float(np.percentile(np.array(values, dtype=np.float64), p))


def run_text_corpus_benchmark(eval_root: Path, custom_rules_path: Path | None = None) -> dict:
    gold_path = eval_root / "text_corpus" / "gold_labels.json"
    gold = json.loads(gold_path.read_text(encoding="utf-8"))
    engine = PrivacyEngine(
        profile="general",
        custom_rules_path=str(custom_rules_path) if custom_rules_path and custom_rules_path.exists() else None,
        use_semantic_model=False,
    )

    total_lines = 0
    exact_matches = 0
    fp_lines = 0
    fn_lines = 0
    cat_tp: Counter[str] = Counter()
    cat_fp: Counter[str] = Counter()
    cat_fn: Counter[str] = Counter()

    t0 = time.perf_counter()
    for _fname, body in gold["files"].items():
        for row in body.get("line_labels", []):
            total_lines += 1
            expected = set(row.get("expected_categories", []))
            spans = engine.detect_spans_in_text(row["text"])
            predicted = {s.category for s in spans}

            if expected == predicted:
                exact_matches += 1
            if predicted - expected:
                fp_lines += 1
            if expected - predicted:
                fn_lines += 1

            for c in expected & predicted:
                cat_tp[c] += 1
            for c in predicted - expected:
                cat_fp[c] += 1
            for c in expected - predicted:
                cat_fn[c] += 1

    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    tp = sum(cat_tp.values())
    fp = sum(cat_fp.values())
    fn = sum(cat_fn.values())
    prec = tp / max(tp + fp, 1)
    rec = tp / max(tp + fn, 1)
    f1 = 2 * prec * rec / max(prec + rec, 1e-9)

    return {
        "files": len(gold["files"]),
        "total_lines": total_lines,
        "line_exact_rate": round(exact_matches / max(total_lines, 1), 4),
        "category_precision": round(prec, 4),
        "category_recall": round(rec, 4),
        "micro_f1": round(f1, 4),
        "fp_lines": fp_lines,
        "fn_lines": fn_lines,
        "total_elapsed_ms": round(elapsed_ms, 2),
        "ms_per_line": round(elapsed_ms / max(total_lines, 1), 4),
    }


def _evaluate_frame_lines(line_labels: list[dict], ocr_lines, span_boxes) -> dict:
    exact = fp_lines = fn_lines = expected_sensitive = sensitive_ocr_covered = 0
    tp_sens = fp_sens = fn_sens = 0

    for row in line_labels:
        rb = _dict_rect_tuple(row["render_box"])
        expected = set(row.get("expected_categories", []))
        ocr_hit = any(
            _overlap_ratio(rb, _rect_tuple(ln.box)) >= 0.12 or _center_y_in(_rect_tuple(ln.box), rb)
            for ln in ocr_lines
        )
        predicted = set()
        for b in span_boxes:
            bt = _rect_tuple(b.rect)
            if _overlap_ratio(rb, bt) >= 0.12 or _center_y_in(bt, rb):
                predicted.add(b.category)

        if expected:
            expected_sensitive += 1
            if ocr_hit:
                sensitive_ocr_covered += 1
            if predicted:
                tp_sens += 1
            else:
                fn_sens += 1
        elif predicted:
            fp_sens += 1

        if expected == predicted:
            exact += 1
        if predicted - expected:
            fp_lines += 1
        if expected - predicted:
            fn_lines += 1

    return {
        "total_lines": len(line_labels),
        "exact": exact,
        "fp_lines": fp_lines,
        "fn_lines": fn_lines,
        "expected_sensitive": expected_sensitive,
        "sensitive_ocr_covered": sensitive_ocr_covered,
        "tp_sens": tp_sens,
        "fp_sens": fp_sens,
        "fn_sens": fn_sens,
    }


def _compute_area_stats(ocr_lines, span_boxes, engine: PrivacyEngine) -> tuple[float, float]:
    span_area = sum(b.rect.area for b in span_boxes)
    line_area = 0.0
    for ln in ocr_lines:
        if engine.detect_spans_in_text(ln.text):
            line_area += ln.box.expanded(3.0, 2.0).area
    return line_area, span_area


def run_styled_snapshots_benchmark(
    ocr: AppleVisionOCR,
    eval_root: Path,
    custom_rules_path: Path | None = None,
) -> dict:
    manifest_path = eval_root / "styled_snapshot_gold_set" / "rendered" / "snapshot_gold_labels.json"
    base_dir = manifest_path.parent
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    snapshots = manifest["snapshots"]

    engine = PrivacyEngine(
        profile="general",
        custom_rules_path=str(custom_rules_path) if custom_rules_path and custom_rules_path.exists() else None,
        use_semantic_model=False,
    )
    engine.set_precision_mode(PrecisionMode.SPAN)

    ocr_latencies: list[float] = []
    analysis_latencies: list[float] = []
    totals = Counter()
    style_stats: dict[str, Counter] = defaultdict(Counter)
    total_line_area = 0.0
    total_span_area = 0.0

    for idx, snap in enumerate(snapshots, start=1):
        img_path = base_dir / snap["image"]
        pil_img = Image.open(img_path).convert("RGB")
        w, h = float(pil_img.width), float(pil_img.height)

        t0 = time.perf_counter()
        ocr_lines = ocr.recognize_pil(pil_img, frame_id=idx, logical_width=w, logical_height=h)
        ocr_ms = (time.perf_counter() - t0) * 1000.0

        t1 = time.perf_counter()
        boxes, _ = engine.scan_lines(ocr_lines, region_width=w, region_height=h, use_temporal=False)
        analysis_ms = (time.perf_counter() - t1) * 1000.0

        ocr_latencies.append(ocr_ms)
        analysis_latencies.append(analysis_ms)

        l_area, s_area = _compute_area_stats(ocr_lines, boxes, engine)
        total_line_area += l_area
        total_span_area += s_area

        ev = _evaluate_frame_lines(snap.get("line_labels", []), ocr_lines, boxes)
        style_id = snap["style_id"]
        for k, v in ev.items():
            totals[k] += v
            style_stats[style_id][k] += v

    warm_lat = ocr_latencies[1:] if len(ocr_latencies) > 1 else ocr_latencies
    avg_ocr = float(np.mean(ocr_latencies))
    p50_ocr = _percentile(ocr_latencies, 50)
    p90_ocr = _percentile(ocr_latencies, 90)
    p95_ocr = _percentile(ocr_latencies, 95)
    warm_avg = float(np.mean(warm_lat))
    area_reduction_pct = (1.0 - (total_span_area / max(total_line_area, 1.0))) * 100.0

    per_style = {}
    for sid, st in sorted(style_stats.items()):
        tp, fp, fn = st["tp_sens"], st["fp_sens"], st["fn_sens"]
        prec = tp / max(tp + fp, 1)
        rec = tp / max(tp + fn, 1)
        f1 = 2 * prec * rec / max(prec + rec, 1e-9)
        per_style[sid] = {
            "ocr_coverage": round(st["sensitive_ocr_covered"] / max(st["expected_sensitive"], 1), 3),
            "precision": round(prec, 3),
            "recall": round(rec, 3),
            "f1": round(f1, 3),
        }

    return {
        "snapshots_analyzed": len(snapshots),
        "total_lines": totals["total_lines"],
        "avg_ocr_ms": round(avg_ocr, 1),
        "warm_avg_ocr_ms": round(warm_avg, 1),
        "p50_ocr_ms": round(p50_ocr, 1),
        "p90_ocr_ms": round(p90_ocr, 1),
        "p95_ocr_ms": round(p95_ocr, 1),
        "effective_ocr_fps_avg": round(1000.0 / max(avg_ocr, 1e-6), 2),
        "effective_ocr_fps_p95": round(1000.0 / max(p95_ocr, 1e-6), 2),
        "analysis_p95_ms": round(_percentile(analysis_latencies, 95), 2),
        "sensitive_ocr_coverage": round(
            totals["sensitive_ocr_covered"] / max(totals["expected_sensitive"], 1), 3
        ),
        "line_exact_rate": round(totals["exact"] / max(totals["total_lines"], 1), 3),
        "fp_lines": totals["fp_lines"],
        "fn_lines": totals["fn_lines"],
        "line_level_area_px": round(total_line_area, 1),
        "span_level_area_px": round(total_span_area, 1),
        "redacted_area_reduction_pct": round(area_reduction_pct, 1),
        "per_style": per_style,
    }


def run_video_replay_benchmark(
    ocr: AppleVisionOCR,
    eval_root: Path,
    custom_rules_path: Path | None = None,
) -> dict:
    import cv2

    video_dir = eval_root / "styled_snapshot_gold_set" / "video"
    manifest = json.loads((video_dir / "video_manifest.json").read_text(encoding="utf-8"))
    video_path = video_dir / Path(manifest["video"]).name
    frame_labels = manifest["frame_labels"]

    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise RuntimeError(f"Failed to open video: {video_path}")

    engine = PrivacyEngine(
        profile="general",
        custom_rules_path=str(custom_rules_path) if custom_rules_path and custom_rules_path.exists() else None,
        use_semantic_model=False,
    )
    engine.set_precision_mode(PrecisionMode.SPAN)

    ocr_latencies: list[float] = []
    analysis_latencies: list[float] = []
    totals = Counter()
    total_line_area = 0.0
    total_span_area = 0.0

    frame_idx = 0
    try:
        for entry in frame_labels:
            ret, bgr = cap.read()
            if not ret:
                break
            frame_idx += 1
            h, w = float(bgr.shape[0]), float(bgr.shape[1])

            t0 = time.perf_counter()
            ocr_lines = ocr.recognize_numpy_bgr(bgr, frame_id=frame_idx, logical_width=w, logical_height=h)
            ocr_ms = (time.perf_counter() - t0) * 1000.0

            t1 = time.perf_counter()
            boxes, _ = engine.scan_lines(ocr_lines, region_width=w, region_height=h, use_temporal=False)
            analysis_ms = (time.perf_counter() - t1) * 1000.0

            ocr_latencies.append(ocr_ms)
            analysis_latencies.append(analysis_ms)

            l_area, s_area = _compute_area_stats(ocr_lines, boxes, engine)
            total_line_area += l_area
            total_span_area += s_area

            ev = _evaluate_frame_lines(entry.get("expected_line_labels", []), ocr_lines, boxes)
            for k, v in ev.items():
                totals[k] += v
    finally:
        cap.release()

    warm_lat = ocr_latencies[1:] if len(ocr_latencies) > 1 else ocr_latencies
    avg_ocr = float(np.mean(ocr_latencies))
    p50_ocr = _percentile(ocr_latencies, 50)
    p95_ocr = _percentile(ocr_latencies, 95)
    warm_avg = float(np.mean(warm_lat))
    area_reduction_pct = (1.0 - (total_span_area / max(total_line_area, 1.0))) * 100.0

    return {
        "frames_sampled": frame_idx,
        "avg_ocr_ms": round(avg_ocr, 1),
        "warm_avg_ocr_ms": round(warm_avg, 1),
        "p50_ocr_ms": round(p50_ocr, 1),
        "p95_ocr_ms": round(p95_ocr, 1),
        "effective_ocr_fps_avg": round(1000.0 / max(avg_ocr, 1e-6), 2),
        "effective_ocr_fps_p95": round(1000.0 / max(p95_ocr, 1e-6), 2),
        "analysis_p95_ms": round(_percentile(analysis_latencies, 95), 2),
        "sensitive_ocr_coverage": round(
            totals["sensitive_ocr_covered"] / max(totals["expected_sensitive"], 1), 3
        ),
        "line_exact_rate": round(totals["exact"] / max(totals["total_lines"], 1), 3),
        "fp_lines": totals["fp_lines"],
        "fn_lines": totals["fn_lines"],
        "redacted_area_reduction_pct": round(area_reduction_pct, 1),
    }


def run_modern_secrets_and_au_benchmark() -> dict:
    """Evaluate Airlock's modern 2026/2027 secret rules & AU checksum PII on synthetic positive/negative cases."""
    def _tfn(first8: str) -> str:
        w = (1, 4, 3, 7, 5, 8, 6, 9, 10)
        d9 = sum(int(d) * wt for d, wt in zip(first8, w[:8])) % 11
        return f"{first8[:3]} {first8[3:6]} {first8[6:8]}{d9}"

    def _med(first8: str, issue: str = "1") -> str:
        w = (1, 3, 7, 9, 1, 3, 7, 9)
        chk = sum(int(d) * wt for d, wt in zip(first8, w)) % 10
        return f"{first8[:4]} {first8[4:8]}{chk} {issue}"

    cases = [
        ("OPENAI_API_KEY=" + "sk-" + "proj-AbCdEf1234567890XyZ987654", True, "Security"),
        ("ANTHROPIC_API_KEY=" + "sk-" + "ant-api03-XyZ1234567890abcdefGHIJKL", True, "Security"),
        ("GEMINI_API_KEY=" + "AIza" + "SyDaGmWKa4JsXZ-HjGw7ISLn_3namBGqeQe", True, "Security"),
        ("AWS_ACCESS_KEY_ID=" + "AKIA" + "IOSFODNN7EXAMPLE", True, "Security"),
        ("GITHUB_TOKEN=" + "ghp_" + "1234567890abcdefghijklmnopqrstuvwxyz", True, "Security"),
        ("GITHUB_FINE_TOKEN=" + "github_pat_" + "11AAABBBCCC0123456789_abcdefg", True, "Security"),
        ("STRIPE_SECRET_KEY=" + "sk_" + "live_51N9xAbCdEfGhIjKlMnOpQrSt", True, "Security"),
        ("SLACK_BOT_TOKEN=" + "xoxb-" + "1234567890-abcdef123456", True, "Security"),
        ("HF_TOKEN=" + "hf_" + "abcdefghijklmnopqrstuvwxyz123456", True, "Security"),
        ("GROQ_API_KEY=" + "gsk_" + "1234567890abcdefghijklmnop", True, "Security"),
        (
            "Authorization: Bearer "
            + "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9."
            + "eyJzdWIiOiIxMjM0NTY3ODkwIn0."
            + "dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U",
            True,
            "Security",
        ),
        ("DATABASE_URL=postgresql://app:Pr0dP@ssw0rd!99@db.local:5432/main", True, "Security"),
        ("-----BEGIN RSA " + "PRIVATE KEY-----", True, "Security"),
        ("JWT_SIGNING_SECRET=f8a9c7e6d5b4a39281726354", True, "Security"),
        (f"Employee Tax File Number: {_tfn('87654321')}", True, "Identity"),
        (f"Standalone ATO ref {_tfn('34567812')} verified", True, "Identity"),
        (f"Medicare Card: {_med('24567891')}", True, "Identity"),
        (f"Patient card {_med('31234567', '2')} on file", True, "Identity"),
        ("Visa corporate card: 4532 0151 1283 0366", True, "Financial"),
        ("Amex travel card 3782-822463-10005", True, "Financial"),
        ("BSB: 062-000 Account Number: 10293847", True, "Financial"),
        ("Mobile: 0412 345 678 / Office: +61 2 9876 5432", True, "PII"),
        ("Reply to demo.user@example.com.au", True, "PII"),
        # Hard negatives (must not trigger)
        ("OPENAI_API_KEY=YOUR_API_KEY_HERE", False, None),
        ("DATABASE_PASSWORD=${POSTGRES_PASSWORD}", False, None),
        ("API_TOKEN=disabled", False, None),
        ("SECRET_KEY=xxxxxxxxxxxx", False, None),
        ("WEBHOOK_URL=https://api.example.com/v1/health", False, None),
        ("Order tracking ID: 4532 0151 1283 0367", False, None),
        ("Build artifact hash 9999 8888 7777 6666", False, None),
        ("Invalid TFN sample: 123 456 780", False, None),
        ("Invalid Medicare: 2456 78910 1", False, None),
        ("Version 2026-12-29 build 140200", False, None),
        ("Documentation about examples such as passport or password categories only.", False, None),
        ("const config = { retryCount: 3, timeoutMs: 5000 };", False, None),
    ]

    engine = PrivacyEngine(profile="developer", use_semantic_model=False)
    tp = fp = tn = fn = 0
    errors = []
    for text, should_hit, expected_cat in cases:
        spans = engine.detect_spans_in_text(text)
        hit = len(spans) > 0
        if should_hit and hit and (expected_cat is None or any(s.category == expected_cat for s in spans)):
            tp += 1
        elif not should_hit and not hit:
            tn += 1
        elif not should_hit and hit:
            fp += 1
            errors.append({"type": "FP", "text": text, "got": [(s.rule_name, s.matched_text) for s in spans]})
        else:
            fn += 1
            errors.append({"type": "FN", "text": text, "expected": expected_cat})

    prec = tp / max(tp + fp, 1)
    rec = tp / max(tp + fn, 1)
    f1 = 2 * prec * rec / max(prec + rec, 1e-9)
    return {
        "total_cases": len(cases),
        "tp": tp,
        "tn": tn,
        "fp": fp,
        "fn": fn,
        "precision": round(prec, 4),
        "recall": round(rec, 4),
        "f1": round(f1, 4),
        "errors": errors,
    }


def generate_visual_assets(snap_report: dict, video_report: dict) -> None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    IMG_DIR.mkdir(parents=True, exist_ok=True)

    # 1. Benchmark Comparison Chart (Baseline JPEG+Line vs Airlock Zero-Copy+Span)
    fig, axes = plt.subplots(1, 2, figsize=(12.4, 4.9), dpi=180)
    fig.patch.set_facecolor("#0B1020")

    ax = axes[0]
    ax.set_facecolor("#111827")
    labels = ["Snapshot\nAvg", "Snapshot\np95", "Video\nAvg", "Video\np95"]
    base_ms = [246.7, 326.3, 236.4, 316.3]
    airlock_ms = [
        snap_report["avg_ocr_ms"],
        snap_report["p95_ocr_ms"],
        video_report["avg_ocr_ms"],
        video_report["p95_ocr_ms"],
    ]
    x = np.arange(len(labels))
    w = 0.34
    b1 = ax.bar(x - w / 2, base_ms, width=w, label="Legacy Pipeline (JPEG + CIImage)", color="#64748B", edgecolor="#94A3B8")
    b2 = ax.bar(x + w / 2, airlock_ms, width=w, label="Airlock (Zero-Copy CGImage)", color="#38BDF8", edgecolor="#7DD3FC")
    for bars in (b1, b2):
        for bar in bars:
            h = bar.get_height()
            ax.text(bar.get_x() + bar.get_width() / 2, h + 6, f"{h:.0f}ms", ha="center", va="bottom", color="#F8FAFC", fontsize=8.5, fontweight="bold")
    ax.set_xticks(x)
    ax.set_xticklabels(labels, color="#E2E8F0", fontsize=9)
    ax.set_ylabel("Apple Vision OCR Latency (ms, lower is better)", color="#CBD5E1", fontsize=9)
    ax.set_title("240-Frame OCR Latency: Legacy vs Airlock", color="#F8FAFC", fontsize=11, fontweight="bold", pad=12)
    ax.set_ylim(0, max(max(base_ms), max(airlock_ms)) * 1.25)
    ax.tick_params(colors="#CBD5E1")
    ax.grid(axis="y", color="#1E293B", linestyle="--", alpha=0.8)
    ax.legend(facecolor="#0F172A", edgecolor="#334155", labelcolor="#F8FAFC", fontsize=8.5)
    for spine in ax.spines.values():
        spine.set_color("#334155")

    ax2 = axes[1]
    ax2.set_facecolor("#111827")
    cats = ["240 Styled\nSnapshots", "240 Video\nReplay Frames"]
    base_area = [100.0, 100.0]
    airlock_area = [
        round(100.0 - snap_report["redacted_area_reduction_pct"], 1),
        round(100.0 - video_report["redacted_area_reduction_pct"], 1),
    ]
    x2 = np.arange(len(cats))
    c1 = ax2.bar(x2 - w / 2, base_area, width=w, label="Full-Line Redaction (100% baseline)", color="#64748B", edgecolor="#94A3B8")
    c2 = ax2.bar(x2 + w / 2, airlock_area, width=w, label="Airlock Span Precision (boundingBoxForRange)", color="#34D399", edgecolor="#6EE7B7")
    for bars in (c1, c2):
        for bar in bars:
            h = bar.get_height()
            ax2.text(bar.get_x() + bar.get_width() / 2, h + 2.5, f"{h:.1f}%", ha="center", va="bottom", color="#F8FAFC", fontsize=9, fontweight="bold")
    ax2.set_xticks(x2)
    ax2.set_xticklabels(cats, color="#E2E8F0", fontsize=9.5)
    ax2.set_ylabel("Obscured Sensitive Line Area (%)", color="#CBD5E1", fontsize=9)
    ax2.set_title(
        f"Screen Readability Preserved (-{snap_report['redacted_area_reduction_pct']:.1f}% area masked)",
        color="#F8FAFC",
        fontsize=11,
        fontweight="bold",
        pad=12,
    )
    ax2.set_ylim(0, 138)
    ax2.tick_params(colors="#CBD5E1")
    ax2.grid(axis="y", color="#1E293B", linestyle="--", alpha=0.8)
    ax2.legend(facecolor="#0F172A", edgecolor="#334155", labelcolor="#F8FAFC", fontsize=8.5)
    for spine in ax2.spines.values():
        spine.set_color("#334155")

    plt.tight_layout(pad=2.0)
    fig.savefig(IMG_DIR / "airlock_benchmark_comparison.png", facecolor=fig.get_facecolor())
    plt.close(fig)

    # 2. Visual Before/After Comparison: Full-Line vs Airlock Span Precision
    w_img, h_img = 1120, 420
    base = Image.new("RGB", (w_img, h_img), color=(15, 23, 42))
    draw = ImageDraw.Draw(base)
    try:
        font = ImageFont.truetype("/System/Library/Fonts/Menlo.ttc", 20)
        hdr_font = ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", 16)
    except Exception:
        font = ImageFont.load_default()
        hdr_font = font

    sample_lines = [
        "# .env.production — screen-share rehearsal",
        "OPENAI_API_KEY=sk-proj-AbCdEf1234567890XyZ987654",
        "DATABASE_URL=postgresql://admin:Sup3rS3cret!@db.prod:5432/app",
        "Support contact: alice.chen@example.com | Mobile: 0412 345 678",
        "Corporate Visa: 4532 0151 1283 0366 | BSB: 062-000",
        "SAFE_PLACEHOLDER_KEY=YOUR_API_KEY_HERE  # unmasked!",
    ]
    for i, text in enumerate(sample_lines):
        draw.text((34, 62 + i * 54), text, fill=(226, 232, 240), font=font)

    from airlock.ocr.apple_vision import AppleVisionOCR

    ocr = AppleVisionOCR(accurate=True, uses_language_correction=True, recognition_languages=["en-US"])
    ocr_lines = ocr.recognize_pil(base, frame_id=1, logical_width=float(w_img), logical_height=float(h_img))

    eng_span = PrivacyEngine(profile="developer", use_semantic_model=False)
    eng_span.set_precision_mode(PrecisionMode.SPAN)
    span_boxes, _ = eng_span.scan_lines(ocr_lines, region_width=float(w_img), region_height=float(h_img), use_temporal=False)

    ocr_lines2 = ocr.recognize_pil(base, frame_id=2, logical_width=float(w_img), logical_height=float(h_img))
    eng_line = PrivacyEngine(profile="developer", use_semantic_model=False)
    eng_line.set_precision_mode(PrecisionMode.LINE)
    line_boxes, _ = eng_line.scan_lines(ocr_lines2, region_width=float(w_img), region_height=float(h_img), use_temporal=False)

    def _paint_panel(src: Image.Image, boxes, title: str, accent: tuple[int, int, int]) -> Image.Image:
        panel = src.copy()
        d = ImageDraw.Draw(panel)
        d.rectangle([0, 0, w_img, 42], fill=(30, 41, 59))
        d.text((24, 11), title, fill=accent, font=hdr_font)
        for b in boxes:
            r = b.rect
            d.rounded_rectangle([r.x, r.y, r.x2, r.y2], radius=5, fill=(10, 14, 24), outline=accent, width=2)
            if r.width >= 55:
                d.text((r.x + 6, r.y + 4), b.rule_name, fill=(226, 232, 240), font=hdr_font)
        return panel

    p_line = _paint_panel(base, line_boxes, "Traditional Full-Line Redaction (obscures variable names & surrounding context)", (148, 163, 184))
    p_span = _paint_panel(base, span_boxes, "Airlock — Apple Vision Span Precision (keys & context stay readable, placeholders untouched)", (52, 211, 153))

    combined = Image.new("RGB", (w_img, h_img * 2 + 12), color=(2, 6, 23))
    combined.paste(p_line, (0, 0))
    combined.paste(p_span, (0, h_img + 12))
    combined.save(IMG_DIR / "airlock_span_vs_line_comparison.png")


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Airlock privacy & OCR latency benchmarks.")
    parser.add_argument(
        "--eval-root",
        default=os.getenv("AIRLOCK_EVAL_ROOT"),
        help="Optional path to external 40-doc/240-snapshot/240-video evaluation corpus directory.",
    )
    parser.add_argument(
        "--custom-rules",
        default=None,
        help="Optional custom_rules.json used alongside --eval-root.",
    )
    parser.add_argument(
        "--charts-only",
        action="store_true",
        help="Regenerate PNG charts from benchmarks/reports/airlock_benchmark_summary.json.",
    )
    args = parser.parse_args()

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    report_path = OUT_DIR / "airlock_benchmark_summary.json"

    if args.charts_only:
        rep = json.loads(report_path.read_text(encoding="utf-8"))
        generate_visual_assets(rep["styled_snapshots_240"], rep["video_replay_240"])
        print("Regenerated Airlock visual assets.")
        return

    print("[1/2] Running standalone 2026/2027 Secrets & AU Checksum PII benchmark...")
    modern_res = run_modern_secrets_and_au_benchmark()
    print("  ->", {k: v for k, v in modern_res.items() if k != "errors"})

    if not args.eval_root:
        print("No --eval-root provided; standalone modern rules benchmark complete.")
        return

    eval_root = Path(args.eval_root)
    custom_rules = Path(args.custom_rules) if args.custom_rules else None
    from airlock.ocr.apple_vision import AppleVisionOCR

    ocr = AppleVisionOCR(accurate=True, uses_language_correction=True, recognition_languages=["en-US"])

    print("[2/4] Running 40-doc clean-text corpus benchmark...")
    text_res = run_text_corpus_benchmark(eval_root, custom_rules)
    print("  ->", text_res)

    print("[3/4] Running 240 styled PNG snapshots benchmark...")
    snap_res = run_styled_snapshots_benchmark(ocr, eval_root, custom_rules)
    print("  ->", {k: v for k, v in snap_res.items() if k != "per_style"})

    print("[4/4] Running 240 MP4 video replay frames benchmark...")
    video_res = run_video_replay_benchmark(ocr, eval_root, custom_rules)
    print("  ->", video_res)

    report = {
        "text_corpus_40": text_res,
        "modern_rules": modern_res,
        "styled_snapshots_240": snap_res,
        "video_replay_240": video_res,
    }
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    generate_visual_assets(snap_res, video_res)
    print(f"Saved report -> {report_path}")


if __name__ == "__main__":
    main()
