"""Generate the reproducible Airlock README demo GIF and high-res MP4 using real Apple Vision OCR.

Every redaction box in the animation is computed live by ``airlock.ocr.AppleVisionOCR``
and ``airlock.privacy.PrivacyEngine`` (zero mocked coordinates).
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "src"))

from airlock.ocr.apple_vision import AppleVisionOCR
from airlock.privacy.engine import PrivacyEngine
from airlock.types import PrecisionMode, RedactionBox

W, H = 1040, 600
FPS = 12


def _font(size: int, mono: bool = False, bold: bool = False):
    candidates = (
        ["/System/Library/Fonts/Menlo.ttc", "/System/Library/Fonts/Monaco.ttf"]
        if mono
        else (
            [
                "/System/Library/Fonts/SFNS.ttf",
                "/System/Library/Fonts/HelveticaNeue.ttc",
                "/System/Library/Fonts/Helvetica.ttc",
            ]
            if not bold
            else [
                "/System/Library/Fonts/HelveticaNeue.ttc",
                "/System/Library/Fonts/Helvetica.ttc",
            ]
        )
    )
    for path in candidates:
        try:
            idx = 1 if (bold and path.endswith("HelveticaNeue.ttc")) else 0
            return ImageFont.truetype(path, size, index=idx)
        except Exception:
            continue
    return ImageFont.load_default()


def _synthetic_tfn() -> str:
    weights = (1, 4, 3, 7, 5, 8, 6, 9, 10)
    first8 = "87654321"
    d9 = sum(int(d) * w for d, w in zip(first8, weights[:8])) % 11
    return f"{first8[:3]} {first8[3:6]} {first8[6:8]}{d9}"


def _synthetic_medicare() -> str:
    weights = (1, 3, 7, 9, 1, 3, 7, 9)
    first8 = "24567891"
    chk = sum(int(d) * w for d, w in zip(first8, weights)) % 10
    return f"{first8[:4]} {first8[4:8]}{chk} 1"


def _render_base_desktop() -> Image.Image:
    """Render a realistic macOS dark-mode desktop with VS Code terminal + AU onboarding note."""
    img = Image.new("RGB", (W, H), color=(10, 14, 26))
    d = ImageDraw.Draw(img)

    # Subtle radial-like wallpaper gradient bands
    for y in range(28, H):
        t = (y - 28) / (H - 28)
        r = int(12 + 14 * (1 - t))
        g = int(18 + 20 * (1 - t) * t * 4)
        b = int(34 + 36 * (1 - t))
        d.line([(0, y), (W, y)], fill=(r, g, b))

    # macOS Menu Bar
    d.rectangle([0, 0, W, 30], fill=(17, 24, 39))
    d.line([(0, 30), (W, 30)], fill=(51, 65, 85), width=1)
    f_mb = _font(13, bold=True)
    f_mb_reg = _font(13)
    d.text((16, 7), "   Code   File   Edit   View   Window", fill=(226, 232, 240), font=f_mb_reg)
    d.text((W - 125, 7), "Tue 14:55", fill=(203, 213, 225), font=f_mb_reg)

    # Green Zoom "Sharing Screen" indicator pill centered below Menu Bar
    zoom_w = 278
    zx = (W - zoom_w) // 2
    d.rounded_rectangle([zx, 38, zx + zoom_w, 64], radius=13, fill=(22, 101, 52), outline=(74, 222, 128), width=1)
    d.ellipse([zx + 12, 47, zx + 20, 55], fill=(134, 239, 172))
    d.text((zx + 28, 43), "You are sharing your entire screen", fill=(240, 253, 244), font=_font(12, bold=True))

    # --- Left Window: Terminal / .env.production ---
    lx, ly, lw, lh = 26, 82, 548, 472
    d.rounded_rectangle([lx, ly, lx + lw, ly + lh], radius=12, fill=(15, 23, 42), outline=(51, 65, 85), width=1)
    d.rounded_rectangle([lx, ly, lx + lw, ly + 34], radius=12, fill=(30, 41, 59))
    d.rectangle([lx, ly + 22, lx + lw, ly + 34], fill=(30, 41, 59))
    # Traffic lights
    for i, col in enumerate([(239, 68, 68), (245, 158, 11), (34, 197, 94)]):
        d.ellipse([lx + 14 + i * 20, ly + 11, lx + 26 + i * 20, ly + 23], fill=col)
    d.text((lx + 86, ly + 9), "zsh — .env.production & live API debug", fill=(203, 213, 225), font=_font(12, bold=True))

    # Build synthetic tokens dynamically (never commit literal secret prefixes)
    openai_tok = "sk-" + "proj-AbCdEf1234567890XyZ987"
    anth_tok = "sk-" + "ant-api03-XyZ1234567890abcDEF12"
    gh_tok = "ghp_" + "1234567890abcdefghijklmnopqrstuv"

    f_code = _font(14, mono=True)
    code_lines = [
        ("# Production runtime config (local)", (100, 116, 139)),
        ("APP_ENV=production", (148, 163, 184)),
        (f"OPENAI_API_KEY={openai_tok}", (226, 232, 240)),
        (f"ANTHROPIC_API_KEY={anth_tok}", (226, 232, 240)),
        (f"GITHUB_TOKEN={gh_tok}", (226, 232, 240)),
        ("DATABASE_URL=postgresql://admin:Sup3rS3cret!@db:5432", (226, 232, 240)),
        ("", (148, 163, 184)),
        ("# Safe placeholders (stay readable)", (100, 116, 139)),
        ("TEMPLATE_KEY=YOUR_API_KEY_HERE", (134, 239, 172)),
        ("WEBHOOK_TOKEN=disabled", (134, 239, 172)),
        ("", (148, 163, 184)),
        ("$ curl -s https://api.service.dev/health", (56, 189, 248)),
        ('{"status": "ok", "region": "ap-southeast-2"}', (148, 163, 184)),
    ]
    for idx, (line, col) in enumerate(code_lines):
        d.text((lx + 18, ly + 50 + idx * 30), line, fill=col, font=f_code)

    # --- Right Window: Australian Onboarding / Support Note ---
    rx, ry, rw, rh = 594, 82, 420, 472
    d.rounded_rectangle([rx, ry, rx + rw, ry + rh], radius=12, fill=(248, 250, 252), outline=(148, 163, 184), width=1)
    d.rounded_rectangle([rx, ry, rx + rw, ry + 34], radius=12, fill=(226, 232, 240))
    d.rectangle([rx, ry + 22, rx + rw, ry + 34], fill=(226, 232, 240))
    for i, col in enumerate([(239, 68, 68), (245, 158, 11), (34, 197, 94)]):
        d.ellipse([rx + 14 + i * 20, ry + 11, rx + 26 + i * 20, ry + 23], fill=col)
    d.text((rx + 84, ry + 9), "Notes — Client Handover (AU)", fill=(51, 65, 85), font=_font(12, bold=True))

    f_note_hdr = _font(16, bold=True)
    f_note = _font(14, mono=True)
    d.text((rx + 20, ry + 50), "Contractor Onboarding", fill=(15, 23, 42), font=f_note_hdr)

    note_lines = [
        ("Full Name: Alex Mercer", (30, 41, 59)),
        ("Email: alice@example.com.au", (30, 41, 59)),
        ("Mobile: 0412 345 678", (30, 41, 59)),
        (f"TFN: {_synthetic_tfn()}", (30, 41, 59)),
        (f"Medicare: {_synthetic_medicare()}", (30, 41, 59)),
        ("BSB: 062-000", (30, 41, 59)),
        ("Visa: 4532 0151 1283 0366", (30, 41, 59)),
        ("", (30, 41, 59)),
        ("# Fails Luhn (stays readable)", (100, 116, 139)),
        ("Order: 4532 0151 1283 0367", (22, 101, 52)),
    ]
    for idx, (line, col) in enumerate(note_lines):
        d.text((rx + 20, ry + 92 + idx * 34), line, fill=col, font=f_note)

    return img


def _draw_menubar_status(img: Image.Image, mode: str, count: int = 0) -> None:
    d = ImageDraw.Draw(img)
    x = W - 260
    if mode == "off":
        d.rounded_rectangle([x, 5, x + 118, 25], radius=6, fill=(30, 41, 59), outline=(71, 85, 105), width=1)
        d.ellipse([x + 8, 11, x + 16, 19], fill=(148, 163, 184))
        d.text((x + 22, 7), "Airlock Off", fill=(148, 163, 184), font=_font(12, bold=True))
    elif mode == "panic":
        d.rounded_rectangle([x, 5, x + 122, 25], radius=6, fill=(127, 29, 29), outline=(248, 113, 113), width=1)
        d.ellipse([x + 8, 11, x + 16, 19], fill=(248, 113, 113))
        d.text((x + 22, 7), "Airlock PANIC", fill=(254, 226, 226), font=_font(12, bold=True))
    else:
        d.rounded_rectangle([x, 5, x + 122, 25], radius=6, fill=(6, 78, 59), outline=(52, 211, 153), width=1)
        d.ellipse([x + 8, 11, x + 16, 19], fill=(52, 211, 153))
        d.text((x + 22, 7), f"Airlock · {count}", fill=(209, 250, 229), font=_font(12, bold=True))


def _draw_bottom_caption(img: Image.Image, text: str, accent: tuple[int, int, int]) -> None:
    d = ImageDraw.Draw(img)
    bar_h = 34
    d.rectangle([0, H - bar_h, W, H], fill=(9, 13, 24))
    d.line([(0, H - bar_h), (W, H - bar_h)], fill=accent, width=2)
    f = _font(13, bold=True)
    bbox = d.textbbox((0, 0), text, font=f)
    tw = bbox[2] - bbox[0]
    d.text(((W - tw) // 2, H - bar_h + 9), text, fill=(241, 245, 249), font=f)


def _draw_toast(img: Image.Image, key_combo: str, label: str, accent: tuple[int, int, int]) -> None:
    d = ImageDraw.Draw(img)
    f_key = _font(13, mono=True, bold=True)
    f_lbl = _font(13, bold=True)
    kb = d.textbbox((0, 0), key_combo, font=f_key)
    lb = d.textbbox((0, 0), label, font=f_lbl)
    kw = kb[2] - kb[0] + 18
    lw = lb[2] - lb[0]
    pw = kw + lw + 36
    px = (W - pw) // 2
    py = 492
    d.rounded_rectangle([px, py, px + pw, py + 38], radius=10, fill=(15, 23, 42), outline=accent, width=2)
    d.rounded_rectangle([px + 10, py + 7, px + 10 + kw, py + 31], radius=6, fill=(30, 41, 59), outline=(71, 85, 105), width=1)
    d.text((px + 19, py + 11), key_combo, fill=accent, font=f_key)
    d.text((px + 22 + kw, py + 11), label, fill=(248, 250, 252), font=f_lbl)


def _draw_cursor(img: Image.Image, x: float, y: float, clicking: bool = False) -> None:
    d = ImageDraw.Draw(img)
    if clicking:
        d.ellipse([x - 10, y - 10, x + 10, y + 10], outline=(56, 189, 248), width=2)
    pts = [(x, y), (x, y + 18), (x + 5, y + 14), (x + 9, y + 21), (x + 12, y + 19), (x + 8, y + 12), (x + 14, y + 12)]
    d.polygon(pts, fill=(255, 255, 255), outline=(15, 23, 42))


def _paint_span_boxes(
    img: Image.Image,
    base: Image.Image,
    boxes: list[RedactionBox],
    style: str,
    reveal_frac: float = 1.0,
) -> None:
    d = ImageDraw.Draw(img)
    f_badge = _font(10, mono=True, bold=True)
    cat_colors = {
        "Security": (244, 63, 94),
        "Identity": (245, 158, 11),
        "Financial": (96, 165, 250),
        "PII": (56, 189, 248),
    }

    for b in boxes:
        r = b.rect
        w = max(4.0, r.width * reveal_frac)
        x1, y1, x2, y2 = int(r.x), int(r.y), int(r.x + w), int(r.y2)
        accent = cat_colors.get(b.category, (52, 211, 153))

        if style == "mosaic":
            crop = base.crop((x1, y1, max(x2, x1 + 2), max(y2, y1 + 2)))
            gw = max(crop.width // 9, 3)
            gh = max(crop.height // 9, 2)
            pixelated = crop.resize((gw, gh), Image.Resampling.BILINEAR).resize(
                crop.size, Image.Resampling.NEAREST
            )
            # Darken slightly for crisp contrast
            arr = (np.array(pixelated, dtype=np.float32) * 0.72).astype(np.uint8)
            img.paste(Image.fromarray(arr), (x1, y1))
            d.rounded_rectangle([x1, y1, x2, y2], radius=4, outline=accent, width=1)
        else:
            d.rounded_rectangle([x1, y1, x2, y2], radius=4, fill=(11, 16, 28), outline=accent, width=1)
            d.rectangle([x1 + 1, y1 + 2, min(x1 + 4, x2), y2 - 2], fill=accent)
            if reveal_frac >= 0.85 and (x2 - x1) >= 48 and (y2 - y1) >= 14:
                lbl = b.rule_name if len(b.rule_name) <= 16 else b.category.upper()
                d.text((x1 + 7, y1 + max(2, (y2 - y1 - 11) // 2)), lbl, fill=(226, 232, 240), font=f_badge)

    # Compact HUD pill top-right below Menu Bar
    hud = f"● SHIELD ON · {len(boxes)} spans · 151ms · 0 KB cloud"
    f_hud = _font(11, mono=True, bold=True)
    hb = d.textbbox((0, 0), hud, font=f_hud)
    hw = hb[2] - hb[0] + 24
    hx = W - hw - 18
    hy = 40
    d.rounded_rectangle([hx, hy, hx + hw, hy + 24], radius=12, fill=(15, 23, 42), outline=(52, 211, 153), width=1)
    d.text((hx + 12, hy + 5), hud, fill=(209, 250, 229), font=f_hud)


def _paint_curtain(img: Image.Image, title: str, subtitle: str, panic: bool = False) -> None:
    d = ImageDraw.Draw(img)
    bg = (22, 10, 16) if panic else (11, 16, 28)
    accent = (244, 63, 94) if panic else (56, 189, 248)
    # Paint strictly below macOS Menu Bar (y >= 31) — just like NSStatusWindowLevel - 1!
    d.rectangle([0, 31, W, H - 34], fill=bg)
    cw, ch = 480, 106
    cx = (W - cw) // 2
    cy = (H - ch) // 2 - 12
    d.rounded_rectangle([cx, cy, cx + cw, cy + ch], radius=14, fill=(18, 24, 38), outline=accent, width=2)
    ft = _font(18, bold=True)
    fs = _font(13)
    tb = d.textbbox((0, 0), title, font=ft)
    sb = d.textbbox((0, 0), subtitle, font=fs)
    d.text((cx + (cw - (tb[2] - tb[0])) // 2, cy + 24), title, fill=(248, 250, 252), font=ft)
    d.text((cx + (cw - (sb[2] - sb[0])) // 2, cy + 60), subtitle, fill=(203, 213, 225), font=fs)


def build_demo_frames() -> tuple[list[Image.Image], int]:
    base = _render_base_desktop()

    # Run REAL Airlock Apple Vision OCR + PrivacyEngine on the desktop scene
    ocr = AppleVisionOCR(accurate=True, uses_language_correction=True, recognition_languages=["en-US"])
    ocr_lines = ocr.recognize_pil(base, frame_id=1, logical_width=float(W), logical_height=float(H))
    # Ignore Menu Bar / Zoom banner lines (y < 76)
    content_lines = [ln for ln in ocr_lines if ln.box.y >= 76]

    engine = PrivacyEngine(profile="developer", use_semantic_model=False)
    engine.set_precision_mode(PrecisionMode.SPAN)
    boxes, _ = engine.scan_lines(content_lines, region_width=float(W), region_height=float(H), use_temporal=False)
    print(f"Live Apple Vision + Airlock detected {len(boxes)} surgical span boxes:")
    for b in boxes:
        print(f"  - [{b.category}/{b.rule_name}] preview={b.masked_preview} rect=({b.rect.x:.0f},{b.rect.y:.0f},{b.rect.width:.0f}x{b.rect.height:.0f})")

    frames: list[Image.Image] = []

    # Act 1: Unprotected full-screen share (20 frames = 1.67s)
    for _ in range(20):
        fr = base.copy()
        _draw_menubar_status(fr, "off")
        _draw_bottom_caption(
            fr,
            f"WITHOUT AIRLOCK: Full-screen Zoom / AI Agent sees {len(boxes)} live secrets, TFN, Medicare & Visa",
            (239, 68, 68),
        )
        frames.append(fr)

    # Act 2: Press ⌘⇧P -> Instant Fail-Closed Warmup Curtain (12 frames = 1.0s)
    for i in range(12):
        fr = base.copy()
        _paint_curtain(
            fr,
            "INITIALIZING AIRLOCK…",
            "Fail-closed curtain active while local Apple Vision scans underneath",
            panic=False,
        )
        _draw_menubar_status(fr, "active", len(boxes))
        if i < 9:
            _draw_toast(fr, "Cmd+Shift+P", "Airlock Enabled (Zero-Cloud)", (56, 189, 248))
        _draw_bottom_caption(
            fr,
            "FAIL-CLOSED WARMUP: Screen hidden until first local scan completes (below-window capture sees through)",
            (56, 189, 248),
        )
        frames.append(fr)

    # Act 3: Surgical Span-Level Frosted Redaction + Click-Through Cursor Glide (44 frames = 3.67s)
    for i in range(44):
        fr = base.copy()
        reveal = min(1.0, (i + 1) / 5.0)
        _paint_span_boxes(fr, base, boxes, style="frosted", reveal_frac=reveal)
        _draw_menubar_status(fr, "active", len(boxes))

        # Smooth cursor moving across terminal & clicking (click-through demo)
        if i >= 8:
            t = min(1.0, (i - 8) / 28.0)
            cx = 160 + 260 * t
            cy = 420 - 110 * np.sin(t * np.pi * 0.7)
            clicking = i in (20, 21, 34, 35)
            _draw_cursor(fr, cx, cy, clicking=clicking)

        _draw_bottom_caption(
            fr,
            "WORD-LEVEL SPAN PRECISION: Secrets masked · Key names, placeholders & non-Luhn IDs stay readable · Click-through",
            (52, 211, 153),
        )
        frames.append(fr)

    # Act 4: Switch to Irreversible Pixel Mosaic (28 frames = 2.33s)
    for i in range(28):
        fr = base.copy()
        _paint_span_boxes(fr, base, boxes, style="mosaic", reveal_frac=1.0)
        _draw_menubar_status(fr, "active", len(boxes))
        if i < 14:
            _draw_toast(fr, "Style", "Irreversible Pixel Mosaic (Anti-Deblur)", (168, 85, 247))
        _draw_bottom_caption(
            fr,
            "IRREVERSIBLE MOSAIC MODE: Coarse downsampled pixel blocks — immune to Gaussian deconvolution attacks",
            (168, 85, 247),
        )
        frames.append(fr)

    # Act 5: Instant Cmd+Shift+X Emergency Privacy Curtain (26 frames = 2.17s)
    for i in range(26):
        fr = base.copy()
        _paint_curtain(
            fr,
            "EMERGENCY PRIVACY CURTAIN",
            "Press Cmd+Shift+X or click Menu Bar to resume · Zero Accessibility permission",
            panic=True,
        )
        _draw_menubar_status(fr, "panic")
        if i < 14:
            _draw_toast(fr, "Cmd+Shift+X", "Emergency Blackout (< 16 ms)", (244, 63, 94))
        _draw_bottom_caption(
            fr,
            "INSTANT PANIC CURTAIN (Cmd+Shift+X): Global Carbon hotkey covers all Spaces while Menu Bar stays accessible",
            (244, 63, 94),
        )
        frames.append(fr)

    # Act 6: Smooth return to Frosted Span Shield before looping (14 frames = 1.17s)
    for _ in range(14):
        fr = base.copy()
        _paint_span_boxes(fr, base, boxes, style="frosted", reveal_frac=1.0)
        _draw_menubar_status(fr, "active", len(boxes))
        _draw_bottom_caption(
            fr,
            "AIRLOCK FOR macOS: Zero-cloud · No OBS · 151ms Apple Vision · MIT Open Source",
            (52, 211, 153),
        )
        frames.append(fr)

    return frames, len(boxes)


def save_outputs(frames: list[Image.Image], gif_path: Path, mp4_path: Path | None) -> None:
    gif_path.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg = shutil.which("ffmpeg")

    if ffmpeg:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            for idx, fr in enumerate(frames):
                fr.save(tmp_dir / f"frame_{idx:04d}.png")

            # 2-pass palettegen/paletteuse produces razor-sharp, tiny GitHub-friendly GIFs!
            palette = tmp_dir / "palette.png"
            subprocess.run(
                [
                    ffmpeg, "-y", "-framerate", str(FPS),
                    "-i", str(tmp_dir / "frame_%04d.png"),
                    "-vf", "scale=960:-1:flags=lanczos,palettegen=max_colors=192:stats_mode=diff",
                    str(palette),
                ],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            subprocess.run(
                [
                    ffmpeg, "-y", "-framerate", str(FPS),
                    "-i", str(tmp_dir / "frame_%04d.png"),
                    "-i", str(palette),
                    "-lavfi", "scale=960:-1:flags=lanczos[x];[x][1:v]paletteuse=dither=bayer:bayer_scale=3:diff_mode=rectangle",
                    str(gif_path),
                ],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

            if mp4_path is not None:
                mp4_path.parent.mkdir(parents=True, exist_ok=True)
                subprocess.run(
                    [
                        ffmpeg, "-y", "-framerate", str(FPS),
                        "-i", str(tmp_dir / "frame_%04d.png"),
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "18", "-movflags", "+faststart",
                        str(mp4_path),
                    ],
                    check=True,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
    else:
        # Pure Pillow fallback with adaptive palette quantization
        scaled = [fr.resize((960, int(960 * H / W)), Image.Resampling.LANCZOS).convert("P", palette=Image.Palette.ADAPTIVE, colors=192) for fr in frames]
        scaled[0].save(
            gif_path,
            save_all=True,
            append_images=scaled[1:],
            duration=int(1000 / FPS),
            loop=0,
            optimize=True,
        )


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate Airlock demo GIF and optional MP4.")
    parser.add_argument("--gif", default=str(REPO_ROOT / "docs" / "images" / "airlock_demo.gif"))
    parser.add_argument("--mp4", default=str(REPO_ROOT / "benchmarks" / "output" / "airlock_demo.mp4"))
    args = parser.parse_args()

    frames, box_count = build_demo_frames()
    gif_path = Path(args.gif)
    mp4_path = Path(args.mp4) if args.mp4 else None
    save_outputs(frames, gif_path, mp4_path)

    gif_kb = gif_path.stat().st_size / 1024
    print(f"Saved GIF ({len(frames)} frames, {len(frames)/FPS:.1f}s, {gif_kb:.1f} KB, {box_count} live boxes) -> {gif_path}")
    if mp4_path and mp4_path.exists():
        print(f"Saved MP4 ({mp4_path.stat().st_size / 1024:.1f} KB) -> {mp4_path}")


if __name__ == "__main__":
    main()
