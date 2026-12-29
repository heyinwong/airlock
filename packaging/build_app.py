"""Build standalone macOS Airlock.app bundle and drag-to-Applications DMG installer.

Usage:
    # Light standalone build (~20 MB DMG, zero PyTorch):
    uv run --with pyinstaller python packaging/build_app.py

    # Full local build with built-in GLiNER2 semantic NLP runtime:
    uv run --extra nlp --with pyinstaller python packaging/build_app.py --with-nlp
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
    """Render a crisp macOS squircle Airlock icon and compile it to .icns via iconutil."""
    size = 1024
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    # Dark obsidian macOS rounded-square base
    pad = 84
    d.rounded_rectangle(
        [pad, pad, size - pad, size - pad],
        radius=205,
        fill=(11, 16, 30, 255),
        outline=(56, 189, 248, 220),
        width=16,
    )

    # Inner glowing airlock aperture rings
    cx, cy = size // 2, size // 2
    d.ellipse([cx - 295, cy - 295, cx + 295, cy + 295], fill=(15, 23, 42, 255), outline=(52, 211, 153, 240), width=22)
    d.ellipse([cx - 210, cy - 210, cx + 210, cy + 210], fill=(8, 12, 22, 255), outline=(56, 189, 248, 200), width=12)

    # Stylized shield-gate aperture bars (left/right interlocking airlock doors + glowing slit)
    d.rounded_rectangle([cx - 140, cy - 110, cx - 18, cy + 110], radius=24, fill=(30, 41, 59, 255), outline=(56, 189, 248, 230), width=8)
    d.rounded_rectangle([cx + 18, cy - 110, cx + 140, cy + 110], radius=24, fill=(30, 41, 59, 255), outline=(52, 211, 153, 230), width=8)
    # Center glowing emerald lock bar
    d.rounded_rectangle([cx - 10, cy - 128, cx + 10, cy + 128], radius=10, fill=(52, 211, 153, 255))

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
            "LSUIElement": False,  # Shows in Dock + Menu Bar + opens Control Panel on click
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
    with_nlp: bool = False,
    sign_identity: str = "-",
    create_dmg: bool = True,
) -> tuple[Path, Path | None]:
    build_dir = REPO_ROOT / "build" / ("pyinstaller-nlp" if with_nlp else "pyinstaller")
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
        "onnxruntime",
        "tensorflow",
        "flax",
        "jax",
    ]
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

    if with_nlp:
        for pkg in ("gliner2", "tokenizers", "safetensors", "kernels"):
            cmd.extend(["--collect-all", pkg])
        for meta_pkg in (
            "torch",
            "transformers",
            "gliner2",
            "huggingface-hub",
            "hf-xet",
            "kernels",
            "tokenizers",
            "safetensors",
            "regex",
            "tqdm",
            "requests",
            "certifi",
            "filelock",
            "packaging",
            "pyyaml",
            "numpy",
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
            "huggingface_hub",
            "regex",
        ):
            cmd.extend(["--hidden-import", hidden_nlp])

    cmd.append(str(REPO_ROOT / "packaging" / "app_entry.py"))
    mode_lbl = "FULL (+GLiNER2 NLP)" if with_nlp else "LIGHT (Core Apple Vision)"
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

    # Smoke-test the standalone binary inside Airlock.app
    bin_path = app_path / "Contents" / "MacOS" / "Airlock"
    print("Smoke-testing standalone Airlock.app binary...")
    subprocess.run([str(bin_path), "--check-permissions"], check=True)
    test_cmd = [str(bin_path), "--self-test"]
    if with_nlp:
        test_cmd.append("--nlp")
    subprocess.run(test_cmd, check=True)

    dmg_path: Path | None = None
    if create_dmg:
        suffix = "-nlp-arm64" if with_nlp else "-arm64"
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
        "--with-nlp",
        action="store_true",
        help="Bundle local GLiNER2 + PyTorch runtime inside Airlock.app for one-click NLP toggle.",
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
        with_nlp=args.with_nlp,
        sign_identity=args.sign_identity,
        create_dmg=not args.no_dmg,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
