# Airlock

[![CI](https://github.com/heyinwong/airlock/actions/workflows/ci.yml/badge.svg)](https://github.com/heyinwong/airlock/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/heyinwong/airlock?color=1e8e5a)](https://github.com/heyinwong/airlock/releases/latest)
[![macOS 13+](https://img.shields.io/badge/macOS-13%2B%20Apple%20Silicon-4b5563)](https://github.com/heyinwong/airlock/releases)
[![License: AGPL v3](https://img.shields.io/badge/License-AGPL_v3-slate.svg)](LICENSE)

Local, pre-egress screen privacy and content shield for macOS. Airlock masks API keys, passwords, credit cards, personal identifiers, pop-up notifications, sensitive app windows, custom spoilers, and cross-app cyberbullying on Apple Silicon before pixels reach Zoom, Google Meet, desktop AI agents (such as OpenAI Skydive), or your own screen.

![Airlock Real-Time Pre-Egress Privacy Demo](docs/images/airlock_demo.gif)

<sub>*Every mask above is computed locally by Apple Vision OCR and Airlock's span-level detector on synthetic data.*</sub>

<details>
<summary>Compare full-line blur vs word/span redaction</summary>

![Full-Line Redaction vs Airlock Span Precision](docs/images/airlock_span_vs_line_comparison.png)

</details>

---

## Why I built this

Most screen-sharing leaks happen in a few seconds: switching to a terminal with `.env` open, scrolling past a banking tab, or having a 2FA notification pop up in the top-right corner during a Zoom call. Now that desktop agents like OpenAI Skydive stream the entire macOS desktop continuously without built-in app blacklists or local pixel masking, accidental leaks happen even outside meetings.

An earlier university capstone prototype of mine proved Apple Vision could keep up locally, but it needed OBS Virtual Camera to avoid capturing its own blur window, blurred entire lines of text, and lagged during window drags. Airlock replaces that stack with a native click-through AppKit overlay, word-level redaction, sub-millisecond window/notification tracking, and optional on-device semantic AI (`openai/privacy-filter` ONNX or `GLiNER2`).

---

## How it works

Airlock places a borderless, click-through `NSPanel` (`ignoresMouseEvents=True`, `NSWindowSharingReadOnly`) directly above your apps. External consumers (Zoom, Meet, screen recorders, and visual AI agents) capture the macOS compositor output *with* Airlock's masks already painted on top. Airlock itself calls `CGWindowListCreateImage` with `kCGWindowListOptionOnScreenBelowWindow` (with automatic `ScreenCaptureKit` failover) so it only sees the clean apps underneath and never falls into a self-capture loop.

```text
Zoom / Google Meet / Screen Recorder / Visual AI Agent (Skydive)
   ▲  sees WindowServer composite WITH Airlock masks already painted
   │
Airlock Click-Through NSPanel (ignoresMouseEvents=True, SharingReadOnly)
   • 100% opaque word/span redaction pills, pixel mosaic, or solid blackout
   • 30 Hz frosted live blur while dragging/scrolling (fail-closed)
   • 0.3 ms window-level blur over notification banners & sensitive apps
   • Instant emergency blackout curtain (Cmd+Shift+X, zero Accessibility perm)
   ▲
   │  captures ONLY pixels strictly below Airlock's window ID
Your Real Desktop Apps (Terminal, IDE, Browser, Notes)
   │  zero-copy CGImageRef -> Apple Vision OCR -> boundingBoxForRange
   ▼
Deterministic Rules & Checksums (Luhn, ATO TFN Mod-11, Medicare Mod-10)
   + Optional Non-Blocking Local AI (openai/privacy-filter ONNX 50M MoE or GLiNER2)
```

---

## What it protects

### Zero-OCR window & notification shield (30 Hz, ~0.3 ms)
Using `CGWindowListCopyWindowInfo`, Airlock tracks visible window bounds in front-to-back Z-order without waiting for OCR:
- Pop-up macOS Notification Center banners (SMS 2FA codes, iMessage, Slack previews) are blurred immediately when they appear.
- Sensitive apps (`1Password`, `Bitwarden`, `Keychain Access`, `Messages`, `WhatsApp`, `Signal`, `Telegram`, `Mail`, plus any app you add from the menu bar) are automatically blurred across only their exposed, unoccluded pixels.
- Multi-display mode creates synchronized overlays across every connected screen, and an optional workspace watcher auto-starts Airlock when Zoom, Teams, ChatGPT, Loom, or OBS launches.

### Word and sub-word span redaction
Apple Vision runs directly on zero-copy `CGImageRef` frames without JPEG encode/decode roundtrips. Character offsets are mapped via UTF-16 `NSRange` and `VNRecognizedText.boundingBoxForRange_error_`, refined for space-less `.env` and database URI strings so `OPENAI_API_KEY=` stays readable while the secret value is hidden. On the 240-snapshot and 240-frame video benchmarks, span redaction leaves **45% more screen area readable** on sensitive lines than full-line blur.

### Secrets, checksums, and motion safety
- **Developer & cloud secrets**: OpenAI, Anthropic, Google, AWS, GitHub, GitLab, Stripe, Slack, HuggingFace, Groq, xAI, OpenRouter, Vercel, Supabase, JWTs, PEM private keys, DB URI passwords, and entropy-checked `.env` values (rejecting placeholders like `YOUR_API_KEY_HERE`, `${VAR}`, and `disabled`).
- **Mathematical checksums**: ISO Luhn + IIN credit cards, Australian ATO TFN Mod-11, Australian Medicare Mod-10, AU BSB/account numbers, and spaced `+61`/`04xx` phone numbers, plus 1:1 ASCII homoglyph folding for Menlo/Fira Code slashed-zero (`Ø`) OCR glitches.
- **30 Hz fail-closed motion blur**: If pixels directly under active masks move or ≥25% of grid cells shift during a drag or scroll, Airlock paints an irreversible frosted blur within 33 ms and holds it until the post-motion OCR scan finishes (~150 ms after release). Unrelated corner animations (≤6.25% of the screen) do not trigger full-screen blur.
- **Global shortcuts without Accessibility permission**: Carbon HIToolbox `RegisterEventHotKey` powers `Cmd+Shift+X` (Emergency Curtain) and `Cmd+Shift+P` (Pause/Resume) across all Spaces.
- **Sanitized local logs**: `~/.airlock/logs/audit.jsonl` records masked previews (`sk-p••••••7654`), rule names, and timings. Raw secrets are never written to disk.

### Custom rules, file/PDF upload, and natural language ("Tell AI")
Open **Rules…** from the control panel or menu bar to customize exactly what gets hidden and what stays visible on any standard Mac (no external GPU server or API key required):
- **Must-Hide & Never-Hide (Allowlist)**: Add words, phrases, or project codenames; allowlist entries take top priority and override Regex, local PII AI, and toxicity detectors.
- **Upload a file or resume**: Import `.txt` / `.csv` wordlists directly, or scan a personal `.pdf` / `.md` / `.txt` document locally via macOS PDFKit to extract your own name, email, phone, address, and IDs into a personal must-hide list.
- **Tell AI in English or Chinese**: Write instructions like `"Hide Dune 3 spoilers, PROJ- IDs, and cyberbullying; never hide test@example.com"` to compile structured rules offline with the built-in parser (or optionally point it at any OpenAI-compatible endpoint such as local Mac Ollama).

### Cross-app cyberbullying & content shield (21.8 MB ONNX, ~6 ms)
Unlike browser-only extensions that break when a site changes its DOM, Airlock filters abusive text at the macOS visual layer across Discord, X, Reddit, Slack, Mail, messaging apps, and game chats:
- Runs `minuva/MiniLMv2-toxic-jigsaw-onnx` (Apache 2.0, **21.8 MB** quantized ONNX) on `onnxruntime` (~70 ms load, **6.2 ms** per 11-line batch on Apple Silicon CPU) alongside local CJK harassment patterns and developer-safe guards (so `"kill the zombie worker process"` stays unmasked).
- Renders filtered lines with a calm neutral cover (`Hidden · Content filtered`) and pairs with 30 Hz scroll blur so toxic text is covered before the page settles.

### Local semantic AI (optional, non-blocking)
When enabled in the control panel or via `--nlp`, a dedicated background worker scores lines that deterministic rules miss without slowing down the ~150 ms Regex path:
- **Default (`openai/privacy-filter` ONNX q4)**: OpenAI's Apache-2.0 1.5B MoE model (only **50M active parameters** per pass) with constrained BIOES Viterbi decoding running on `onnxruntime` (~21 MB runtime, zero PyTorch). Loads in ~1 s, scores 10–11 lines in ~70–78 ms, and catches free-form names, street addresses, account/student IDs, and credentials with zero false positives on our 40-doc benchmark.
- **Optional (`GLiNER2`)**: Available via `--nlp-backend gliner2` for broader conceptual business/project phrases (such as revenue forecasts) at higher memory and latency cost.

---

## Benchmarks (Apple Silicon, macOS)

Evaluated on a 40-document contextual corpus (491 lines), 240 styled PNG snapshots across 6 visual variants, 240 MP4 replay frames, and a 35-case secrets & Australian checksum suite.

![Airlock OCR Latency & Readability Benchmarks](docs/images/airlock_benchmark_comparison.png)

### Visual pipeline: Legacy (JPEG + Full-Line) vs Airlock (Zero-Copy `CGImage` + Span)

| Benchmark | Metric | Legacy | **Airlock** | Change |
| :--- | :--- | ---: | ---: | ---: |
| **240 Styled PNG Snapshots** | Avg OCR latency | 246.7 ms | **153.3 ms** | **-37.9%** |
| | p50 / p95 OCR latency | 274.8 / 326.3 ms | **157.6 / 198.9 ms** | **-42.6% / -39.0%** |
| | Effective OCR FPS (avg / p95) | 4.05 / 3.07 | **6.52 / 5.03** | **+61% / +64%** |
| | Sensitive OCR coverage | 0.844 | **0.884** | **+4.0 pp** |
| | Hidden area on sensitive lines | 100.0% | **55.1%** | **-44.9%** |
| **240 MP4 Video Frames** | Avg OCR latency | 236.4 ms | **151.5 ms** | **-35.9%** |
| | p50 / p95 OCR latency | 267.6 / 316.3 ms | **156.2 / 195.4 ms** | **-41.6% / -38.2%** |
| | Analysis p95 latency | 2.00 ms | **1.18 ms** | **-41.0%** |
| | Sensitive OCR coverage | 0.822 | **0.884** | **+6.2 pp** |
| | Hidden area on sensitive lines | 100.0% | **54.9%** | **-45.1%** |

### Local detector comparison (40-document text corpus, 491 lines)

| Mode | Total time (40 docs) | Per-doc | Binary Precision | Binary Recall | FP lines | Runtime footprint |
| :--- | ---: | ---: | ---: | ---: | ---: | :--- |
| **Regex + Checksums only** | 21 ms | 0.5 ms | **1.000** | 0.878 | **0** | ~21 MB |
| **Regex + `openai/privacy-filter` (ONNX q4)** | **1,454 ms** | **36.4 ms** | **1.000** | 0.878* | **0** | ~45 MB (no PyTorch) |
| **Regex + `GLiNER2` (PyTorch, 7 labels)** | 8,460 ms | 211.5 ms | 0.938 | **0.956** | 27 | ~693 MB |

<sub>*`openai/privacy-filter` targets concrete PII/secrets (names, addresses, emails, phones, DOBs, accounts, URLs, secrets) rather than conceptual business prose, which keeps false positives at 0 while catching free-form personal text (`my name is ...`, `my student number is ...`, unformatted street addresses) in ~70 ms.</sub>

### Modern secrets & visual stress suites

| Suite | Precision | Recall | F1 / Exact | Notes |
| :--- | ---: | ---: | ---: | :--- |
| **Modern Secrets & AU PII (35 cases)** | **1.000** | **1.000** | **1.000** | 23 TP, 12 TN, 0 FP on placeholders & bad checksums |
| **Snapshots — Baseline 14px** | **1.000** | **0.876** | **0.934 F1** | 100% OCR coverage |
| **Snapshots — Dark Mode 14px** | **0.997** | **0.831** | **0.907 F1** | 100% OCR coverage |
| **Snapshots — Highlighted 12px** | **1.000** | **0.871** | **0.931 F1** | 100% OCR coverage |
| **Snapshots — Tiny 8px Low Contrast** | **1.000** | **0.117** | **0.210 F1** | OCR floor at 8px low contrast |

---

## Known limitations

- **Non-visual Accessibility access**: Visual overlays stop screen sharing, screenshots, and pixel-based agents, but if a desktop agent (such as OpenAI Skydive) also holds macOS **Accessibility** permission, it can read text directly from underlying app accessibility trees. For sensitive apps, keep Accessibility restricted or close them during autonomous runs.
- **Very small or low-contrast fonts**: Apple Vision recall drops sharply at 8px low-contrast gray text (`0.117` recall in our stress suite). For sensitive terminals or dashboards, use normal readable sizes or add the app to Airlock's window-level blackout list.
- **Notarization**: Public release binaries are currently ad-hoc signed until Developer ID notarization is funded, so macOS Gatekeeper requires removing the quarantine attribute once (`xattr -cr /Applications/Airlock.app`).

---

## Install & quickstart (macOS 13+, Apple Silicon)

### Option 1: Standalone macOS App (`.dmg`)

1. Download the latest DMG from [GitHub Releases](https://github.com/heyinwong/airlock/releases/latest) and drag **Airlock.app** into `/Applications`.
2. Clear macOS quarantine once (for unsigned builds):
   ```bash
   xattr -cr /Applications/Airlock.app
   ```
3. Launch **Airlock** and grant **Screen Recording** permission when prompted, then restart once.

### Option 2: Run from source via `uv`

Requires macOS 13+, Python 3.11–3.13, and [`uv`](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/heyinwong/airlock.git
cd airlock

# Core lightweight install (Apple Vision + deterministic rules)
uv sync --extra dev

# Optional: add fast local openai/privacy-filter ONNX runtime (~21 MB, no PyTorch)
uv sync --extra onnx

# Diagnostics & live smoke test
uv run airlock --check-permissions
uv run airlock --self-test
uv run airlock --self-test --nlp

# Launch the native macOS app
uv run airlock
```

### Build `.app` & `.dmg` locally

```bash
# Lightweight core DMG (~21 MB)
uv run --with pyinstaller python packaging/build_app.py

# Recommended ONNX build with openai/privacy-filter (~45 MB, no PyTorch)
uv run --extra onnx --with pyinstaller python packaging/build_app.py --with-onnx

# Full build with both openai/privacy-filter ONNX and GLiNER2
uv run --extra onnx --extra nlp --with pyinstaller python packaging/build_app.py --with-nlp
```

### Run tests

```bash
uv run pytest -v
```

---

## Repository structure

```text
DESIGN.md                 # Visual tokens, native macOS vibrancy contract & subtraction rules
src/airlock/
├── types.py              # Rect, DisplayInfo, OCRLine, DetectionSpan, RedactionBox, Telemetry
├── coords.py             # AppKit <-> Quartz <-> Vision <-> Retina coordinate math
├── ui_tokens.py          # Centralized DESIGN.md colors & SF Symbol helpers
├── capture/
│   ├── adaptive.py       # Quartz primary with automatic ScreenCaptureKit failover
│   ├── quartz_capture.py # CGWindowListCreateImage(OnScreenBelowWindow)
│   ├── sck_capture.py    # ScreenCaptureKit fallback excluding overlay window
│   └── window_tracker.py # 0.3 ms Z-order window & notification banner blackout tracker
├── ocr/
│   ├── apple_vision.py   # Zero-copy CGImageRef -> VNRecognizeTextRequest
│   └── span_mapper.py    # UTF-16 NSRange + boundingBoxForRange_error_ + sub-word refiner
├── privacy/
│   ├── validators.py     # Luhn + IIN, ATO TFN Mod-11, AU Medicare Mod-10, Shannon entropy
│   ├── rules.py          # Secrets & Australian PII deterministic rules
│   ├── policy.py         # Profiles (developer, au_personal, general) & JSON settings
│   ├── custom_policy.py  # Block/allow lists, PDFKit/CSV import, offline & OpenAI-compat NL compiler
│   ├── content_shield.py # 21.8 MB ONNX cyberbullying / hate-speech shield (~6 ms/batch)
│   ├── openai_filter.py  # Optional openai/privacy-filter (50M MoE) ONNX + BIOES Viterbi
│   ├── semantic.py       # Optional GLiNER2 local backend
│   └── engine.py         # Multi-span scanner, homoglyph folding, async semantic cache
├── overlay/
│   ├── window.py         # Click-through NSPanel (ignoresMouseEvents, SharingReadOnly)
│   └── renderer.py       # Frosted pills, irreversible mosaic, live motion blur, window blackout
├── input/
│   ├── hotkey.py         # Carbon HIToolbox global hotkeys (zero Accessibility perm)
│   └── typing_monitor.py # Optional listen-only typing shield
├── pipeline/
│   ├── controller.py     # 30 Hz capture, masked-box motion blur, async OCR + AI workers
│   └── logger.py         # Sanitized local JSONL audit & OCR latency logs
├── menubar/
│   ├── app.py            # Native NSStatusBar app, multi-display manager, auto-trigger watcher
│   ├── control_panel.py  # Native macOS vibrancy control panel & synthetic live demo
│   ├── policy_editor.py  # Custom rules, Tell AI compiler, file/PDF upload & cyberbullying tab
│   └── roi_selector.py   # Click-and-drag region selector
└── cli.py                # `airlock` CLI entry point
```

## License

GNU Affero General Public License v3.0 (**AGPL-3.0-only**) — see [LICENSE](LICENSE). Airlock is free and fully auditable for personal and open-source use; closed-source commercial redistribution requires a separate commercial license from the copyright holder.
