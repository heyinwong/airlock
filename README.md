# Airlock

[![CI](https://github.com/heyinwong/airlock/actions/workflows/ci.yml/badge.svg)](https://github.com/heyinwong/airlock/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/heyinwong/airlock?color=34d399)](https://github.com/heyinwong/airlock/releases/latest)
[![macOS 13+](https://img.shields.io/badge/macOS-13%2B%20Apple%20Silicon-38bdf8)](https://github.com/heyinwong/airlock/releases)
[![License: MIT](https://img.shields.io/badge/License-MIT-slate.svg)](LICENSE)

**A zero-cloud, pre-egress privacy airlock for your Mac's screen — before pixels hit Zoom, Google Meet, or screen-reading AI agents.**

Airlock protects API keys, JWTs, database credentials, credit cards, and personal identifiers **locally on Apple Silicon before a single pixel leaves your machine**. No OBS virtual cameras, no cloud OCR, no plaintext secret logs — just a lightweight native macOS Menu Bar app with a click-through compositor shield.

![Airlock Real-Time Pre-Egress Privacy Demo](docs/images/airlock_demo.gif)

<sub>*Every redaction box in the demo above is computed live by Airlock's Apple Vision OCR + span-level privacy engine (100% synthetic data). Full-line vs span-level detail below:*</sub>

<details>
<summary>Compare Traditional Full-Line Redaction vs Airlock Span Precision</summary>

![Full-Line Redaction vs Airlock Span Precision](docs/images/airlock_span_vs_line_comparison.png)

</details>

---

## How the Airlock Works

Traditional blur tools either run *after* pixels already leave your computer or force you through clunky OBS virtual cameras that break normal full-screen sharing. Airlock operates as a **one-way optical barrier** directly inside the macOS WindowServer compositor:

```text
┌─────────────────────────────────────────────────────────────────────────┐
│  External Consumer (Zoom / Meet / Screenshot / Computer-Use AI Agent)   │
│  Captures WindowServer composite INCLUDING Airlock masks (Pre-Egress)   │
└──────────────────────────────────▲──────────────────────────────────────┘
                                   │ NSWindowSharingReadOnly
┌──────────────────────────────────┴──────────────────────────────────────┐
│  Airlock Click-Through NSWindow (ignoresMouseEvents=True)               │
│  • Frosted Glass / Irreversible Pixel Mosaic / Solid Blackout           │
│  • Fail-Closed Privacy Curtain (Warmup · Scroll · Typing · Panic ⌘⇧X)  │
└──────────────────────────────────▲──────────────────────────────────────┘
                                   │ kCGWindowListOptionOnScreenBelowWindow
┌──────────────────────────────────┴──────────────────────────────────────┐
│  Your Real Desktop Apps Underneath (Terminal · IDE · Browser · Docs)    │
│  • Mouse clicks, typing, and scrolling pass straight through            │
│  • Airlock captures ONLY pixels strictly below itself → zero self-loop  │
└──────────────────────────────────┬──────────────────────────────────────┘
                                   │ Zero-Copy CGImageRef (No JPEG!)
                                   ▼
   Apple Vision OCR (en-US) + boundingBoxForRange_error_ + Sub-Word Refiner
                                   │
                                   ▼
   Modern Secrets & Checksum Engine (Luhn · ATO Mod-11 · Medicare Mod-10)
```

---

## Key Features

1. **Native Click-Through Compositor Shield (No OBS Required)**
   - Borderless transparent AppKit `NSWindow` (`ignoresMouseEvents=True`, `NSWindowSharingReadOnly`) floats over normal and full-screen Spaces while remaining cleanly beneath the macOS Menu Bar dropdown.
   - Captures *only* windows below itself via `CGWindowListCreateImage(..., kCGWindowListOptionOnScreenBelowWindow, overlay.windowNumber)` — completely breaking the self-capture feedback loop even when the full-screen Fail-Closed curtain is raised.
   - **Automatic `ScreenCaptureKit` Failover**: seamlessly switches to `SCContentFilter` excluding Airlock's overlay window if Quartz ever fails to return frames.
   - **4×4 Spatial Motion Grid**: distinguishes true scrolling/window-switching (`≥35%` of screen cells moving) from single-corner animations (YouTube videos, Slack GIFs) so corner motion still triggers instant local OCR without flashing a full-screen curtain.
   - **Display Hotplug & App Ignore List**: listens to `NSApplicationDidChangeScreenParametersNotification` to auto-realign when plugging/unplugging external monitors, and supports per-app pause from the Menu Bar (while `⌘⇧X` Emergency Curtain always overrides).
2. **Word / Sub-Word Surgical Redaction**
   - Zero-copy `CGImageRef → VNImageRequestHandler` pipeline removes CPU JPEG encode/decode latency and compression noise.
   - Resolves exact character spans (UTF-16 `NSRange`-safe for emojis & CJK) via Apple Vision `VNRecognizedText.boundingBoxForRange_error_`, enhanced with a hybrid sub-word refiner for space-less `.env` and DB URI tokens (`OPENAI_API_KEY=████`, `postgresql://admin:████@db.prod:5432/app`).
   - Preserves **45% more readable screen area** on sensitive lines than full-line blurring.
3. **2026/2027 Secrets & Australian PII Rule Engine**
   - **AI / Cloud / Dev Secrets**: OpenAI (`sk-proj-`), Anthropic (`sk-ant-`), Google (`AIza`), AWS (`AKIA`/`ASIA`), GitHub (`ghp_`/`github_pat_`), GitLab, Stripe, Slack, HuggingFace, Groq/xAI/OpenRouter/Vercel/Supabase, JWTs, PEM private keys, DB URI passwords, and entropy-checked `.env` secrets (with smart placeholder rejection for `YOUR_API_KEY_HERE`, `${VAR}`, `disabled`).
   - **Official Mathematical Checksums**: ISO **Luhn + IIN prefix** credit cards, **Australian ATO TFN Mod-11**, **Australian Medicare Mod-10**, Australian BSB + bank accounts, and spaced/dashed `+61`/`04xx` Australian phone numbers.
   - **Monospace OCR Homoglyph Shield**: 1:1 length-preserving ASCII folding heals common Menlo/Fira Code slashed-zero (`Ø`/`ø`) and Cyrillic `і` OCR glitches without shifting bounding-box offsets.
   - **Optional Local Contextual NLP**: Non-blocking background GLiNER2 worker (`uv sync --extra nlp`, or bundled via `--with-nlp`) loads offline from local HuggingFace cache on demand without ever delaying deterministic Regex redactions.
4. **Native macOS Menu Bar & Instant Panic Curtain**
   - Clean `NSStatusBar` SF Symbol status item with Display / Drag-ROI selector, 3 mask styles (`Frosted Glass`, `Irreversible Pixel Mosaic`, `Solid Blackout`), rule-pack toggles, and one-click macOS permission diagnostics.
   - System-wide **Carbon HIToolbox** hotkeys work across all Spaces **without Accessibility permission**:
     - `⌘⇧X` — Instant Emergency Privacy Curtain (< 16 ms)
     - `⌘⇧P` — Pause / Resume Airlock
   - **Zero-Plaintext Audit Logs**: `~/.airlock/logs/audit.jsonl` records only masked previews (`sk-p••••••7654`), rule names, and latency — raw secrets are never written to disk.

---

## Empirical Benchmarks (Apple Silicon, macOS)

Evaluated apples-to-apples against our 40-document contextual corpus, 240 styled PNG snapshots (6 visual stress variants), 240 MP4 video replay frames, and a 35-case 2026/2027 Secrets & AU Checksum suite.

![Airlock OCR Latency & Readability Benchmarks](docs/images/airlock_benchmark_comparison.png)

### Visual Pipeline: Legacy (JPEG + Full-Line) vs Airlock (Zero-Copy `CGImage` + Span Precision)

| Benchmark | Metric | Legacy Pipeline | **Airlock** | Improvement |
| :--- | :--- | ---: | ---: | ---: |
| **240 Styled PNG Snapshots** | Avg OCR Latency | 246.7 ms | **153.3 ms** | **-37.9%** |
| | p50 / p95 OCR Latency | 274.8 / 326.3 ms | **157.6 / 198.9 ms** | **-42.6% / -39.0%** |
| | Effective OCR FPS (avg / p95) | 4.05 / 3.07 | **6.52 / 5.03** | **+61% / +64%** |
| | Sensitive OCR Coverage | 0.844 | **0.884** | **+4.0 pp** |
| | Obscured Sensitive Line Area | 100.0% | **55.1%** | **-44.9% less hidden** |
| **240 MP4 Video Frames** | Avg OCR Latency | 236.4 ms | **151.5 ms** | **-35.9%** |
| | p50 / p95 OCR Latency | 267.6 / 316.3 ms | **156.2 / 195.4 ms** | **-41.6% / -38.2%** |
| | Effective OCR FPS (avg / p95) | 4.23 / 3.16 | **6.60 / 5.12** | **+56% / +62%** |
| | Analysis p95 Latency | 2.00 ms | **1.18 ms** | **-41.0%** |
| | Sensitive OCR Coverage | 0.822 | **0.884** | **+6.2 pp** |
| | Obscured Sensitive Line Area | 100.0% | **54.9%** | **-45.1% less hidden** |

### Detection Quality Benchmarks

| Suite | Scope | Precision | Recall | F1 / Exact | Notes |
| :--- | :--- | ---: | ---: | ---: | :--- |
| **Modern Secrets & AU PII** | 35 cases (23 pos / 12 hard neg) | **1.000** | **1.000** | **1.000** | 0 FP on placeholders & bad checksums |
| **40-Doc Text Corpus (REGEX)** | 491 lines (`general` profile) | **1.000** | **0.878** | **0.894 exact** | 0 FP, 0.035 ms/line (17.4 ms total) |
| **240 Snapshots — Baseline 14px** | 40 docs | **1.000** | **0.876** | **0.934 F1** | 100% OCR coverage |
| **240 Snapshots — Dark Mode 14px** | 40 docs | **0.997** | **0.831** | **0.907 F1** | 100% OCR coverage |
| **240 Snapshots — Highlighted 12px** | 40 docs | **1.000** | **0.871** | **0.931 F1** | 100% OCR coverage |
| **240 Snapshots — Tiny 8px Low Contrast** | 40 docs (stress limit) | **1.000** | **0.117** | **0.210 F1** | 5.1× higher recall than legacy (0.023) |

---

## Install & Quickstart (macOS 13+, Apple Silicon)

### Option A — Standalone macOS App (`Airlock.dmg`)

1. Download **`Airlock-0.1.0-arm64.dmg`** from [GitHub Releases](https://github.com/heyinwong/airlock/releases/latest) and drag **Airlock.app** into `/Applications`.
2. Because `v0.1.0` is ad-hoc signed (Apple Developer ID notarization planned for `v0.2`), clear macOS quarantine once before first launch:
   ```bash
   xattr -cr /Applications/Airlock.app
   ```
3. Launch **Airlock** from Spotlight / Applications → click the shield icon in your top Menu Bar → grant **Screen Recording** permission once when prompted.

### Option B — Developer CLI via `uv`

Requires **macOS 13+**, **Python 3.11–3.13**, and [`uv`](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/heyinwong/airlock.git
cd airlock

# 1. Install lightweight core environment (~3 seconds)
uv sync --extra dev

# 2. Check macOS permissions & runtime capabilities
uv run airlock --check-permissions

# 3. Run live local smoke test (Quartz capture + Apple Vision span redaction)
uv run airlock --self-test

# 4. Launch native macOS Menu Bar app
uv run airlock

# Or launch with the shield active immediately:
uv run airlock --start-active --profile developer --style frosted
```

### Live Demo Rehearsal (100% Synthetic Data)

Open a built-in synthetic `.env` + Australian PII test window to experience live word-level masking safely:

```bash
uv run python scripts/open_demo_fixture.py
```

### Optional Extras

```bash
# Optional local GLiNER2 contextual NLP detector (non-blocking background worker)
uv sync --extra nlp
uv run airlock --nlp

# Benchmark & chart tools
uv sync --extra bench
uv run python benchmarks/run_benchmarks.py
```

### Building the Standalone `.app` & `.dmg` Locally

```bash
# Lightweight build (~20 MB DMG, pure Apple Vision + Regex)
uv run --with pyinstaller python packaging/build_app.py

# Full standalone build with bundled local GLiNER2 NLP toggle
uv run --extra nlp --with pyinstaller python packaging/build_app.py --with-nlp
```

### Running Tests

```bash
uv run pytest -v
```

Includes a live macOS WindowServer isolation test (`tests/test_capture_overlay.py`) proving empirically that external capture (`OnScreenOnly`) receives the redaction overlay while Airlock's `OnScreenBelowWindow` capture sees strictly the underlying window with zero self-capture loop.

---

## Repository Structure

```text
src/airlock/
├── types.py              # Rect, DisplayInfo, OCRLine, DetectionSpan, RedactionBox, Telemetry
├── coords.py             # AppKit <-> Quartz <-> Vision <-> Retina coordinate math
├── capture/
│   ├── adaptive.py       # Quartz primary with automatic ScreenCaptureKit failover
│   ├── quartz_capture.py # Primary: CGWindowListCreateImage(OnScreenBelowWindow)
│   └── sck_capture.py    # Fallback: ScreenCaptureKit excluding overlay NSWindow
├── ocr/
│   ├── apple_vision.py   # Zero-copy CGImageRef -> VNRecognizeTextRequest (en-US)
│   └── span_mapper.py    # UTF-16 NSRange + boundingBoxForRange_error_ + sub-word refiner
├── privacy/
│   ├── validators.py     # Luhn + IIN, ATO TFN Mod-11, AU Medicare Mod-10, Shannon entropy
│   ├── rules.py          # 2026/2027 AI/Cloud/JWT/.env & AU PII rule pack
│   ├── policy.py         # Profiles (developer, au_personal, general) & JSON settings
│   ├── semantic.py       # Optional lazy GLiNER2 local NLP backend
│   └── engine.py         # Multi-span scanner, homoglyph folding, temporal persistence
├── overlay/
│   ├── window.py         # Click-through NSWindow (ignoresMouseEvents, SharingReadOnly)
│   └── renderer.py       # CoreGraphics Frosted / Irreversible Mosaic / Solid / Curtain UI
├── input/
│   ├── hotkey.py         # Carbon HIToolbox RegisterEventHotKey (zero Accessibility perm)
│   └── typing_monitor.py # Optional listen-only Quartz CGEventTap typing shield
├── pipeline/
│   ├── controller.py     # Adaptive async OCR worker + fail-closed state machine
│   └── logger.py         # Sanitized local JSONL audit & OCR latency logs
├── menubar/
│   ├── app.py            # Native NSStatusBar Menu Bar app
│   ├── control_panel.py  # Native dark Control Panel & 1-Click Live Demo window
│   └── roi_selector.py   # Pure AppKit click-and-drag region selector
└── cli.py                # `airlock` CLI entry point
```

---

## License

MIT License — see [LICENSE](LICENSE).
