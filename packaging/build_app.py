"""Build standalone macOS Airlock.app bundle and drag-to-Applications DMG installer.

Usage:
    # Light standalone build (~21 MB DMG, Apple Vision + deterministic rules):
    uv run --with pyinstaller python packaging/build_app.py

    # Recommended ONNX build (~45 MB DMG, adds openai/privacy-filter 50M MoE with ZERO PyTorch):
    uv run --extra onnx --with pyinstaller python packaging/build_app.py --with-onnx

    # Full build (bundles both openai/privacy-filter ONNX and GLiNER2 PyTorch):
    uv run --extra onnx --extra nlp --with pyinstaller python packaging/build_app.py --with-nlp
"""

from __future__ import annotations

import argparse
import hashlib
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "src"))

from airlock import __version__


def generate_app_icon_icns(output_icns: Path) -> Path:
    """Render an anodized graphite & glass macOS squircle icon grounded in DESIGN.md."""
    size = 1024
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    # Anodized matte graphite macOS rounded-square base (no cyber neon rings)
    pad = 88
    d.rounded_rectangle(
        [pad, pad, size - pad, size - pad],
        radius=206,
        fill=(28, 32, 39, 255),
        outline=(74, 82, 95, 255),
        width=10,
    )
    # Subtle top anodized highlight bevel
    d.rounded_rectangle(
        [pad + 18, pad + 18, size - pad - 18, size - pad - 18],
        radius=190,
        fill=(34, 39, 48, 255),
        outline=(54, 61, 73, 255),
        width=4,
    )

    # Clean document/window silhouette behind an anodized shutter bar
    win_l, win_t, win_r, win_b = 228, 248, 796, 776
    d.rounded_rectangle(
        [win_l, win_t, win_r, win_b],
        radius=52,
        fill=(244, 246, 249, 255),
        outline=(198, 204, 214, 255),
        width=6,
    )
    # Subtle abstract text rows (upper & lower readable lines)
    d.rounded_rectangle([294, 336, 560, 376], radius=18, fill=(182, 190, 202, 255))
    d.rounded_rectangle([294, 646, 650, 686], radius=18, fill=(182, 190, 202, 255))
    d.rounded_rectangle([294, 578, 490, 614], radius=16, fill=(205, 211, 220, 255))

    # Signature Airlock optical redaction bar cutting cleanly across the middle line
    bar_t, bar_b = 434, 542
    d.rounded_rectangle(
        [182, bar_t, 842, bar_b],
        radius=34,
        fill=(20, 24, 32, 255),
        outline=(118, 128, 144, 255),
        width=8,
    )
    # Precision emerald status indicator pip on the left edge of the shutter bar
    d.rounded_rectangle([216, bar_t + 24, 234, bar_b - 24], radius=9, fill=(46, 174, 118, 255))
    # Subtle horizontal glass sheen line inside shutter bar
    d.rounded_rectangle([272, bar_t + 46, 780, bar_t + 62], radius=8, fill=(56, 64, 78, 255))

    with tempfile.TemporaryDirectory() as tmp:
        iconset = Path(tmp) / "Airlock.iconset"
        iconset.mkdir()
        for px in (16, 32, 128, 256, 512):
            img.resize((px, px), Image.Resampling.LANCZOS).save(iconset / f"icon_{px}x{px}.png")
            img.resize((px * 2, px * 2), Image.Resampling.LANCZOS).save(
                iconset / f"icon_{px}x{px}@2x.png"
            )
        output_icns.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            ["iconutil", "-c", "icns", str(iconset), "-o", str(output_icns)],
            check=True,
        )
    return output_icns


def patch_info_plist(app_path: Path) -> None:
    plist_path = app_path / "Contents" / "Info.plist"
    with plist_path.open("rb") as fh:
        info = plistlib.load(fh)

    info.update(
        {
            "CFBundleName": "Airlock",
            "CFBundleDisplayName": "Airlock",
            "CFBundleIdentifier": "dev.heyinwong.airlock",
            "CFBundleVersion": __version__,
            "CFBundleShortVersionString": __version__,
            "LSUIElement": False,
            "LSMinimumSystemVersion": "13.0",
            "NSHighResolutionCapable": True,
            "NSScreenCaptureUsageDescription": (
                "Airlock scans your display 100% locally using Apple Vision to redact sensitive "
                "credentials and PII before pixels reach screen sharing or AI agents. Zero data "
                "ever leaves your Mac."
            ),
        }
    )
    with plist_path.open("wb") as fh:
        plistlib.dump(info, fh)


def build_app_and_dmg(
    *,
    with_onnx: bool = False,
    with_nlp: bool = False,
    sign_identity: str = "-",
    create_dmg: bool = True,
) -> tuple[Path, Path | None]:
    bundle_onnx = with_onnx or with_nlp
    tag = "pyinstaller-nlp" if with_nlp else ("pyinstaller-onnx" if with_onnx else "pyinstaller")
    build_dir = REPO_ROOT / "build" / tag
    dist_dir = REPO_ROOT / "dist"
    shutil.rmtree(build_dir, ignore_errors=True)
    shutil.rmtree(dist_dir / "Airlock.app", ignore_errors=True)
    shutil.rmtree(dist_dir / "Airlock", ignore_errors=True)

    icns_path = build_dir / "Airlock.icns"
    generate_app_icon_icns(icns_path)

    excludes = [
        "matplotlib",
        "cv2",
        "scipy",
        "pandas",
        "tkinter",
        "_tkinter",
        "IPython",
        "pytest",
        "pip",
        "tensorflow",
        "flax",
        "jax",
    ]
    if not bundle_onnx:
        excludes.extend(["onnxruntime", "tokenizers", "huggingface_hub"])
    if not with_nlp:
        excludes.extend(
            [
                "torch",
                "transformers",
                "gliner2",
                "setuptools",
                "torch.testing",
                "torch.distributed",
                "torch.utils.tensorboard",
            ]
        )

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--windowed",
        "--onedir",
        "--name",
        "Airlock",
        "--icon",
        str(icns_path),
        "--paths",
        str(REPO_ROOT / "src"),
        "--distpath",
        str(dist_dir),
        "--workpath",
        str(build_dir / "work"),
        "--specpath",
        str(build_dir),
        "--osx-bundle-identifier",
        "dev.heyinwong.airlock",
    ]
    for ex in excludes:
        cmd.extend(["--exclude-module", ex])
    for hidden in (
        "objc",
        "AppKit",
        "Cocoa",
        "Foundation",
        "Quartz",
        "Vision",
        "ScreenCaptureKit",
        "CoreMedia",
        "ApplicationServices",
    ):
        cmd.extend(["--hidden-import", hidden])

    if bundle_onnx:
        for pkg in ("onnxruntime", "tokenizers"):
            cmd.extend(["--collect-all", pkg])
        for meta_pkg in (
            "onnxruntime",
            "tokenizers",
            "huggingface-hub",
            "numpy",
            "packaging",
            "requests",
            "certifi",
            "filelock",
            "tqdm",
            "pyyaml",
        ):
            cmd.extend(["--copy-metadata", meta_pkg])
        for hidden_onnx in ("onnxruntime", "tokenizers", "huggingface_hub"):
            cmd.extend(["--hidden-import", hidden_onnx])

    if with_nlp:
        for pkg in ("gliner2", "safetensors", "kernels"):
            cmd.extend(["--collect-all", pkg])
        for meta_pkg in (
            "torch",
            "transformers",
            "gliner2",
            "hf-xet",
            "kernels",
            "safetensors",
            "regex",
            "pydantic",
        ):
            cmd.extend(["--copy-metadata", meta_pkg])
        for hidden_nlp in (
            "torch",
            "transformers",
            "transformers.models.deberta_v2",
            "transformers.models.deberta_v2.modeling_deberta_v2",
            "transformers.models.deberta_v2.tokenization_deberta_v2",
            "transformers.models.deberta_v2.tokenization_deberta_v2_fast",
            "transformers.models.deberta_v2.configuration_deberta_v2",
            "regex",
        ):
            cmd.extend(["--hidden-import", hidden_nlp])

    cmd.append(str(REPO_ROOT / "packaging" / "app_entry.py"))
    mode_lbl = (
        "FULL (+ONNX & GLiNER2)"
        if with_nlp
        else ("ONNX (+openai/privacy-filter)" if with_onnx else "LIGHT (Core Apple Vision)")
    )
    print(f"Running PyInstaller [{mode_lbl}]...")
    subprocess.run(cmd, check=True)

    app_path = dist_dir / "Airlock.app"
    if not app_path.exists():
        raise RuntimeError(f"Expected bundle missing: {app_path}")

    patch_info_plist(app_path)

    print(f"Signing {app_path.name} with identity: {sign_identity!r}...")
    subprocess.run(
        ["codesign", "--force", "--deep", "--sign", sign_identity, str(app_path)],
        check=True,
    )

    bin_path = app_path / "Contents" / "MacOS" / "Airlock"
    print("Smoke-testing standalone Airlock.app binary...")
    subprocess.run([str(bin_path), "--check-permissions"], check=True)
    test_cmd = [str(bin_path), "--self-test"]
    if bundle_onnx:
        test_cmd.extend(["--nlp", "--nlp-backend", "openai_onnx"])
    subprocess.run(test_cmd, check=True)

    dmg_path: Path | None = None
    if create_dmg:
        suffix = "-full-arm64" if with_nlp else ("-onnx-arm64" if with_onnx else "-arm64")
        dmg_path = dist_dir / f"Airlock-{__version__}{suffix}.dmg"
        if dmg_path.exists():
            dmg_path.unlink()

        with tempfile.TemporaryDirectory() as staging:
            stage = Path(staging)
            shutil.copytree(app_path, stage / "Airlock.app", symlinks=True)
            (stage / "Applications").symlink_to("/Applications")
            subprocess.run(
                [
                    "hdiutil",
                    "create",
                    "-volname",
                    f"Airlock {__version__}",
                    "-srcfolder",
                    str(stage),
                    "-ov",
                    "-format",
                    "UDZO",
                    str(dmg_path),
                ],
                check=True,
            )

        sha256 = hashlib.sha256(dmg_path.read_bytes()).hexdigest()
        sha_file = dist_dir / f"{dmg_path.name}.sha256"
        sha_file.write_text(f"{sha256}  {dmg_path.name}\n", encoding="utf-8")

        size_mb = dmg_path.stat().st_size / (1024 * 1024)
        print(f"Built DMG installer  : {dmg_path} ({size_mb:.1f} MB)")
        print(f"SHA256               : {sha256}")

    print(f"Built standalone app : {app_path}")
    return app_path, dmg_path


def main() -> int:
    parser = argparse.ArgumentParser(description="Build standalone Airlock.app and DMG installer.")
    parser.add_argument(
        "--with-onnx",
        action="store_true",
        help="Bundle lightweight onnxruntime + tokenizers for local openai/privacy-filter (no PyTorch).",
    )
    parser.add_argument(
        "--with-nlp",
        action="store_true",
        help="Bundle both openai/privacy-filter ONNX and GLiNER2 PyTorch runtimes.",
    )
    parser.add_argument(
        "--sign-identity",
        default=os.getenv("AIRLOCK_CODESIGN_IDENTITY", "-"),
        help="macOS codesign identity (default: AIRLOCK_CODESIGN_IDENTITY env or '-' ad-hoc).",
    )
    parser.add_argument(
        "--no-dmg",
        action="store_true",
        help="Skip building the .dmg installer (build Airlock.app only).",
    )
    args = parser.parse_args()
    build_app_and_dmg(
        with_onnx=args.with_onnx,
        with_nlp=args.with_nlp,
        sign_identity=args.sign_identity,
        create_dmg=not args.no_dmg,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
