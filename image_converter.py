#!/usr/bin/env python3
"""
Universal Recursive Image Converter (WebP + AVIF)
=================================================

A standalone, non-destructive Python script that recursively scans the directory
it resides in (and all nested subdirectories) to convert supported raster images
into optimized WebP (.webp) and AVIF (.avif) formats.

Dependencies
------------
Required:
    pip install Pillow

Optional (for HEIC / HEIF support):
    pip install pillow-heif

Note: Pillow 11.3+ / 12+ includes native WebP and AVIF support on most platforms.
If WebP or AVIF encoders are unavailable in your Pillow build, upgrade Pillow:
    pip install --upgrade Pillow

Usage
-----
Place this script in any directory and run it:
    python image_converter.py

Optional arguments:
    python image_converter.py --webp-quality 95 --avif-quality 85
    python image_converter.py --dry-run
    python image_converter.py --overwrite
    python image_converter.py --webp-only
    python image_converter.py --avif-only
    python image_converter.py --lossless-webp
    python image_converter.py --no-recursive
    python image_converter.py --help
"""

from __future__ import annotations

import argparse
import importlib
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import time
import venv
import warnings
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

# ---------------------------------------------------------------------------
# Default Configuration Constants (modify as needed)
# ---------------------------------------------------------------------------
DEFAULT_WEBP_QUALITY: int = 100
DEFAULT_AVIF_QUALITY: int = 100
DEFAULT_WEBP_METHOD: int = 6
DEFAULT_AVIF_SPEED: int = 6
PRESERVE_RESOLUTION: bool = True
PRESERVE_ASPECT_RATIO: bool = True
PRESERVE_TRANSPARENCY: bool = True
OVERWRITE_EXISTING: bool = False
LOSSLESS_WEBP: bool = False

# ---------------------------------------------------------------------------
# Dependency & Encoder Bootstrap Constants
# ---------------------------------------------------------------------------
MIN_PYTHON_VERSION: tuple[int, int] = (3, 9)
REQUIRED_PILLOW_SPEC: str = "Pillow>=11.3.0"
OPTIONAL_HEIF_SPEC: str = "pillow-heif>=0.18.0"
_BOOTSTRAP_ENV_VAR: str = "_IMAGE_CONVERTER_BOOTSTRAPPED"
_HEIF_TRIED_ENV_VAR: str = "_IMAGE_CONVERTER_HEIF_TRIED"

# Populated dynamically by load_pillow() after dependency verification
Image: Any = None
ImageOps: Any = None
ImageSequence: Any = None
UnidentifiedImageError: Any = Exception
features: Any = None
HEIF_AVAILABLE: bool = False


def load_pillow() -> bool:
    """Import Pillow and optional pillow-heif into module globals."""
    global Image, ImageOps, ImageSequence, UnidentifiedImageError, features, HEIF_AVAILABLE
    try:
        from PIL import (
            Image as _Image,
            ImageOps as _ImageOps,
            ImageSequence as _ImageSequence,
            UnidentifiedImageError as _UnidentifiedImageError,
            features as _features,
        )
    except ImportError:
        return False

    Image = _Image
    ImageOps = _ImageOps
    ImageSequence = _ImageSequence
    UnidentifiedImageError = _UnidentifiedImageError
    features = _features

    try:
        import pillow_heif  # type: ignore

        pillow_heif.register_heif_opener()
        HEIF_AVAILABLE = True
    except ImportError:
        HEIF_AVAILABLE = False

    return True


def _classify_pip_error(output: str) -> str:
    """Return a concise, human-readable diagnosis for pip failure output."""
    low = output.lower()
    if "no module named pip" in low:
        return "pip is not installed in this Python environment."
    if "externally-managed-environment" in low or "externally managed" in low:
        return "externally-managed-environment"
    if "permission denied" in low or "access is denied" in low or "errno 13" in low:
        return "permission-denied"
    if any(
        tok in low
        for tok in (
            "newconnectionerror",
            "temporary failure in name resolution",
            "name or service not known",
            "connectionerror",
            "readtimeouterror",
            "could not find a version",
            "no matching distribution",
            "proxyerror",
        )
    ):
        return "Unable to reach PyPI (check your internet connection or proxy settings)."
    lines = [ln.strip() for ln in output.strip().splitlines() if ln.strip()]
    return lines[-1] if lines else "Unknown pip installation error."


def _run_pip_install(
    python_exe: str,
    packages: list[str],
    upgrade: bool = False,
) -> tuple[bool, str]:
    """Run `python -m pip install` using trusted PyPI for explicit packages."""
    cmd = [
        python_exe,
        "-m",
        "pip",
        "install",
        "--disable-pip-version-check",
        "--no-input",
    ]
    if upgrade:
        cmd.append("--upgrade")
    cmd.extend(packages)

    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=300,
        )
    except FileNotFoundError:
        return False, "Python executable not found."
    except subprocess.TimeoutExpired:
        return False, "Package installation timed out."
    except OSError as exc:
        return False, f"Failed to launch pip: {exc}"

    if proc.returncode == 0:
        return True, ""

    combined = f"{proc.stdout}\n{proc.stderr}"
    return False, _classify_pip_error(combined)


def _get_isolated_venv_dir() -> Path:
    """Return a user-scoped cache directory for an isolated fallback venv."""
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    else:
        base = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
    return base / "universal_image_converter" / "venv"


def _create_isolated_venv_and_install(packages: list[str]) -> Optional[str]:
    """
    Create a user-local virtual environment when the active Python environment
    is externally managed or read-only, install packages, and return its python path.
    """
    venv_dir = _get_isolated_venv_dir()
    venv_python = (
        venv_dir / "Scripts" / "python.exe"
        if os.name == "nt"
        else venv_dir / "bin" / "python"
    )
    try:
        if not venv_python.exists():
            venv_dir.parent.mkdir(parents=True, exist_ok=True)
            venv.create(venv_dir, with_pip=True)
        ok, err = _run_pip_install(str(venv_python), packages, upgrade=True)
        if ok and venv_python.exists():
            return str(venv_python)
        print(f"  [ERROR] Isolated environment installation failed: {err}", file=sys.stderr)
    except Exception as exc:
        print(f"  [ERROR] Could not create isolated environment: {exc}", file=sys.stderr)
    return None


def _reexec_with_python(python_exe: str, script_path: Path) -> int:
    """Restart the script under `python_exe`, preserving CLI args and preventing loops."""
    sys.stdout.flush()
    sys.stderr.flush()
    env = os.environ.copy()
    env[_BOOTSTRAP_ENV_VAR] = "1"
    cmd = [python_exe, str(script_path), *sys.argv[1:]]
    proc = subprocess.run(cmd, env=env)
    return proc.returncode


def bootstrap_dependencies(args: argparse.Namespace, script_path: Path) -> Optional[int]:
    """
    Detect, install (when needed), and verify Python and Pillow dependencies.
    Returns an int exit code if execution should stop or was delegated to a restarted
    process; returns None when all requirements are satisfied in the current process.
    """
    is_restarted = os.environ.get(_BOOTSTRAP_ENV_VAR) == "1"

    if not is_restarted:
        print("=" * 60)
        print("           UNIVERSAL IMAGE CONVERTER")
        print("                WebP + AVIF")
        print("=" * 60)
        print()

        print("[SETUP] Checking Python environment...")
        if sys.version_info < MIN_PYTHON_VERSION:
            print(
                f"[ERROR] Python {MIN_PYTHON_VERSION[0]}.{MIN_PYTHON_VERSION[1]}+ is required "
                f"(detected {platform.python_version()}).",
                file=sys.stderr,
            )
            return 1

        os_name = platform.system() or "Unknown"
        if os_name not in ("Windows", "Darwin", "Linux"):
            print(f"[WARNING] Unrecognized OS '{os_name}'; proceeding with standard POSIX behavior.")
        print(f"[OK] Python {platform.python_version()} ({os_name}) detected.")
        print()

        print("[SETUP] Checking required dependencies...")
    need_webp = not args.avif_only
    need_avif = not args.webp_only
    pillow_loaded = load_pillow()

    missing_reasons: list[str] = []
    if not pillow_loaded:
        missing_reasons.append("Pillow is not installed.")
    else:
        if need_webp and not features.check("webp"):
            missing_reasons.append("Installed Pillow build lacks WebP encoder support.")
        if need_avif and not features.check("avif"):
            missing_reasons.append("Installed Pillow build lacks AVIF encoder support.")

    if not missing_reasons:
        if os.environ.get(_BOOTSTRAP_ENV_VAR) == "1":
            if need_webp:
                print("[CHECKING] WebP encoder...")
                print("[OK] WebP supported.")
            if need_avif:
                print("[CHECKING] AVIF encoder...")
                print("[OK] AVIF supported.")
            print("[READY] All requirements are satisfied.")
        else:
            print("[OK] All dependencies are already installed.")
            if need_webp:
                print("[OK] WebP supported.")
            if need_avif:
                print("[OK] AVIF supported.")
            print("[READY] Starting image conversion...")
        print()
        return None

    for reason in missing_reasons:
        print(f"[MISSING] {reason}")

    if args.dry_run:
        print(
            "\n[DRY-RUN] Automatic dependency installation is skipped during dry-run.\n"
            f"To install manually, run:\n    {sys.executable} -m pip install --upgrade {REQUIRED_PILLOW_SPEC}",
            file=sys.stderr,
        )
        return 1

    if args.no_auto_install:
        print(
            "\n[INFO] Automatic installation disabled (--no-auto-install).\n"
            f"To install manually, run:\n    {sys.executable} -m pip install --upgrade {REQUIRED_PILLOW_SPEC}",
            file=sys.stderr,
        )
        return 1

    if os.environ.get(_BOOTSTRAP_ENV_VAR) == "1":
        print(
            "\n[ERROR] Required encoders are still unavailable after installation.\n"
            "Your platform or Pillow wheel may lack native WebP/AVIF support.\n"
            f"Try manually:\n    {sys.executable} -m pip install --upgrade --force-reinstall {REQUIRED_PILLOW_SPEC}",
            file=sys.stderr,
        )
        return 1

    # Verify pip is available before attempting installation
    try:
        pip_check = subprocess.run(
            [sys.executable, "-m", "pip", "--version"],
            capture_output=True,
            text=True,
            timeout=15,
        )
        pip_ok = pip_check.returncode == 0
    except Exception:
        pip_ok = False

    if not pip_ok:
        print(
            "[ERROR] pip is not installed in the active Python environment.\n"
            "Recovery options:\n"
            f"  1. Bootstrap pip: {sys.executable} -m ensurepip --upgrade\n"
            "  2. Or install Pillow via your OS package manager / a virtual environment.",
            file=sys.stderr,
        )
        return 1

    action_label = "Upgrading" if pillow_loaded else "Installing"
    print(f"[INSTALLING] {action_label} Pillow...")
    ok, err = _run_pip_install(sys.executable, [REQUIRED_PILLOW_SPEC], upgrade=pillow_loaded)

    if ok:
        print("[SUCCESS] Pillow installed successfully.")
        return _reexec_with_python(sys.executable, script_path)

    if err in ("externally-managed-environment", "permission-denied"):
        print(
            f"[INFO] Active environment does not allow direct package installation ({err}).\n"
            "[INSTALLING] Setting up isolated virtual environment..."
        )
        venv_python = _create_isolated_venv_and_install([REQUIRED_PILLOW_SPEC])
        if venv_python is not None:
            print("[SUCCESS] Pillow installed in isolated environment.")
            return _reexec_with_python(venv_python, script_path)

    print(
        f"[ERROR] Failed to install Pillow: {err}\n"
        "Manual recovery:\n"
        f"  {sys.executable} -m pip install --upgrade {REQUIRED_PILLOW_SPEC}",
        file=sys.stderr,
    )
    return 1


def try_auto_install_heif(args: argparse.Namespace) -> bool:
    """Attempt on-demand installation of pillow-heif when HEIC/HEIF files are detected."""
    global HEIF_AVAILABLE
    if HEIF_AVAILABLE or args.no_auto_install or args.dry_run:
        return False
    if os.environ.get(_HEIF_TRIED_ENV_VAR) == "1":
        return False

    os.environ[_HEIF_TRIED_ENV_VAR] = "1"
    print("[SETUP] HEIC/HEIF images detected. Installing optional 'pillow-heif' support...")
    ok, err = _run_pip_install(sys.executable, [OPTIONAL_HEIF_SPEC], upgrade=False)
    if not ok:
        print(f"  [WARNING] Could not install pillow-heif ({err}). HEIC/HEIF files will be skipped.")
        return False

    importlib.invalidate_caches()
    try:
        import pillow_heif  # type: ignore

        pillow_heif.register_heif_opener()
        HEIF_AVAILABLE = True
        print("[SUCCESS] pillow-heif installed successfully.\n")
        return True
    except Exception as exc:
        print(f"  [WARNING] pillow-heif installed but failed to load ({exc}).")
        return False


# Known unsupported image/vector/RAW formats that Pillow cannot decode natively
UNSUPPORTED_IMAGE_EXTENSIONS: dict[str, str] = {
    ".svg": "Vector format (SVG) is not supported by Pillow",
    ".svgz": "Compressed vector format (SVGZ) is not supported by Pillow",
    ".cr2": "Camera RAW format (CR2) is not supported by Pillow",
    ".cr3": "Camera RAW format (CR3) is not supported by Pillow",
    ".nef": "Camera RAW format (NEF) is not supported by Pillow",
    ".arw": "Camera RAW format (ARW) is not supported by Pillow",
    ".dng": "Camera RAW format (DNG) is not supported by Pillow",
    ".raw": "Camera RAW format (RAW) is not supported by Pillow",
    ".orf": "Camera RAW format (ORF) is not supported by Pillow",
    ".rw2": "Camera RAW format (RW2) is not supported by Pillow",
    ".pef": "Camera RAW format (PEF) is not supported by Pillow",
    ".sr2": "Camera RAW format (SR2) is not supported by Pillow",
    ".raf": "Camera RAW format (RAF) is not supported by Pillow",
    ".ai": "Adobe Illustrator format (AI) is not supported by Pillow",
    ".xcf": "GIMP XCF format is not supported by Pillow",
}

HEIF_EXTENSIONS: set[str] = {".heic", ".heif", ".hif"}
MODERN_EXTENSIONS: set[str] = {".webp", ".avif"}

# Directories that contain VCS/dependency/cache internals rather than user images
SKIP_DIR_NAMES: set[str] = {
    ".git",
    ".hg",
    ".svn",
    "node_modules",
    "__pycache__",
    ".venv",
    "venv",
    ".tox",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
}

# Common non-image extensions to skip without opening file headers
KNOWN_NON_IMAGE_EXTENSIONS: set[str] = {
    ".txt", ".md", ".rst", ".py", ".pyc", ".pyo", ".pyd",
    ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".map",
    ".json", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".env", ".lock",
    ".log", ".csv", ".tsv", ".xml", ".html", ".htm", ".css", ".scss", ".sass", ".less",
    ".woff", ".woff2", ".ttf", ".otf", ".eot",
    ".mp3", ".wav", ".ogg", ".flac", ".aac", ".m4a",
    ".mp4", ".webm", ".mov", ".avi", ".mkv",
    ".zip", ".tar", ".gz", ".bz2", ".xz", ".7z", ".rar",
    ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx",
    ".exe", ".dll", ".so", ".dylib", ".bin", ".obj", ".o", ".a", ".lib",
    ".wasm", ".sql", ".db", ".sqlite", ".sqlite3",
    ".c", ".h", ".cpp", ".hpp", ".rs", ".go", ".java", ".cs", ".php", ".rb", ".sh", ".bat", ".ps1",
}


@dataclass
class ConversionConfig:
    """Runtime configuration derived from defaults and CLI arguments."""

    root_dir: Path
    webp_quality: int = DEFAULT_WEBP_QUALITY
    avif_quality: int = DEFAULT_AVIF_QUALITY
    webp_method: int = DEFAULT_WEBP_METHOD
    avif_speed: int = DEFAULT_AVIF_SPEED
    overwrite: bool = OVERWRITE_EXISTING
    dry_run: bool = False
    webp_only: bool = False
    avif_only: bool = False
    lossless_webp: bool = LOSSLESS_WEBP
    recursive: bool = True


@dataclass
class ImageGroup:
    """Snapshot of files sharing the same (directory, stem) in a folder."""

    directory: Path
    stem: str
    non_modern_sources: list[Path] = field(default_factory=list)
    webp_file: Optional[Path] = None
    avif_file: Optional[Path] = None


@dataclass
class ConversionStats:
    """Aggregated statistics for the final conversion summary."""

    directories_scanned: int = 0
    source_images: int = 0
    webp_created: int = 0
    avif_created: int = 0
    outputs_skipped: int = 0
    unsupported_images: int = 0
    failed_conversions: int = 0
    naming_conflicts: int = 0
    total_original_size: int = 0
    total_webp_size: int = 0
    total_avif_size: int = 0
    comparable_orig_for_webp: int = 0
    comparable_orig_for_avif: int = 0


def check_encoders(need_webp: bool, need_avif: bool) -> tuple[bool, bool]:
    """Verify that Pillow supports WebP and AVIF encoding."""
    has_webp = bool(features.check("webp"))
    has_avif = bool(features.check("avif"))

    missing: list[str] = []
    if need_webp and not has_webp:
        missing.append("WebP")
    if need_avif and not has_avif:
        missing.append("AVIF")

    if missing:
        print(
            f"ERROR: Missing required Pillow encoder(s): {', '.join(missing)}.\n"
            f"Installed Pillow version: {getattr(Image, '__version__', 'unknown')}\n"
            "Upgrade Pillow to a modern version with native WebP and AVIF support:\n"
            "    pip install --upgrade Pillow",
            file=sys.stderr,
        )
        sys.exit(1)

    return has_webp, has_avif


def format_size(num_bytes: int) -> str:
    """Format a byte count into a human-readable string."""
    if num_bytes < 1024:
        return f"{num_bytes} B"
    value = float(num_bytes)
    for unit in ("KB", "MB", "GB", "TB"):
        value /= 1024.0
        if value < 1024.0 or unit == "TB":
            return f"{value:.1f} {unit}" if unit != "KB" else f"{value:.0f} KB"
    return f"{num_bytes} B"


def calc_reduction_pct(original_bytes: int, output_bytes: int) -> Optional[float]:
    """Return size reduction percentage (negative if output is larger)."""
    if original_bytes <= 0:
        return None
    return (1.0 - (output_bytes / original_bytes)) * 100.0


def safe_relpath(path: Path, root: Path) -> str:
    """Return a clean POSIX-style relative path for terminal display."""
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return str(path)


def get_registered_extensions() -> set[str]:
    """Return lowercase file extensions supported by Pillow."""
    Image.init()
    return {ext.lower() for ext in Image.registered_extensions().keys()}


def _has_image_magic_bytes(path: Path) -> bool:
    """Fast 16-byte header check before invoking Pillow on unknown extensions."""
    try:
        with open(path, "rb") as fh:
            hdr = fh.read(16)
    except OSError:
        return False

    if len(hdr) < 4:
        return False

    return (
        hdr.startswith(b"\xff\xd8\xff")  # JPEG
        or hdr.startswith(b"\x89PNG\r\n\x1a\n")  # PNG
        or hdr.startswith((b"GIF87a", b"GIF89a"))  # GIF
        or (hdr[:4] == b"RIFF" and hdr[8:12] == b"WEBP")  # WebP
        or (len(hdr) >= 12 and hdr[4:8] == b"ftyp")  # AVIF / HEIF / ISOBMFF
        or hdr.startswith(b"BM")  # BMP
        or hdr.startswith((b"II*\x00", b"MM\x00*"))  # TIFF
        or hdr.startswith((b"\x00\x00\x01\x00", b"\x00\x00\x02\x00"))  # ICO / CUR
        or hdr.startswith(b"DDS ")  # DDS
        or hdr.startswith(b"8BPS")  # PSD
        or (hdr[0:1] == b"P" and hdr[1:2] in b"123456" and hdr[2:3] in b" \t\r\n")  # PPM/PGM/PBM
    )


def probe_image_content(path: Path) -> bool:
    """Attempt content-based image detection for files with unknown extensions."""
    if not _has_image_magic_bytes(path):
        return False
    try:
        with Image.open(path) as img:
            return bool(img.format)
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError):
        return False


def scan_directories(
    root_dir: Path,
    recursive: bool,
    registered_exts: set[str],
    stats: ConversionStats,
    script_path: Path,
) -> tuple[list[ImageGroup], list[tuple[Path, str]]]:
    """
    Recursively scan directories using os.scandir without following symlink loops.

    Returns:
        (ordered list of ImageGroups, list of (unsupported_path, reason))
    """
    groups_map: dict[tuple[Path, str], ImageGroup] = {}
    unsupported_files: list[tuple[Path, str]] = []
    visited_dirs: set[tuple[int, int]] = set()
    script_name = script_path.name
    last_progress = time.monotonic()
    printed_progress = False

    def walk_dir(current_dir: Path) -> None:
        nonlocal last_progress, printed_progress
        try:
            dir_stat = current_dir.stat()
        except OSError as exc:
            print(f"  [WARNING] Cannot access directory {safe_relpath(current_dir, root_dir)}: {exc}")
            return

        dir_id = (dir_stat.st_dev, dir_stat.st_ino)
        if dir_id in visited_dirs:
            return
        visited_dirs.add(dir_id)
        stats.directories_scanned += 1

        now = time.monotonic()
        if now - last_progress >= 0.5:
            print(
                f"\r  Scanning... {stats.directories_scanned} directories checked",
                end="",
                flush=True,
            )
            last_progress = now
            printed_progress = True

        try:
            with os.scandir(current_dir) as it:
                entries = sorted(it, key=lambda e: e.name.lower())
        except OSError as exc:
            print(f"  [WARNING] Cannot list directory {safe_relpath(current_dir, root_dir)}: {exc}")
            return

        subdirs: list[Path] = []
        for dir_entry in entries:
            try:
                if dir_entry.is_symlink():
                    # Avoid symlink loops for directories and avoid touching symlinked files
                    continue
                is_dir = dir_entry.is_dir(follow_symlinks=False)
                is_file = False if is_dir else dir_entry.is_file(follow_symlinks=False)
            except OSError:
                continue

            if is_dir:
                if recursive and dir_entry.name not in SKIP_DIR_NAMES:
                    subdirs.append(Path(dir_entry.path))
                continue

            if not is_file:
                continue

            entry = Path(dir_entry.path)
            if dir_entry.name == script_name:
                try:
                    if entry.resolve() == script_path:
                        continue
                except OSError:
                    continue

            ext = entry.suffix.lower()

            # Explicitly report known unsupported formats (SVG, RAW, HEIC without pillow-heif)
            if ext in HEIF_EXTENSIONS and not HEIF_AVAILABLE:
                unsupported_files.append(
                    (entry, "HEIC/HEIF requires optional dependency: pip install pillow-heif")
                )
                continue

            if ext in UNSUPPORTED_IMAGE_EXTENSIONS and ext not in registered_exts:
                unsupported_files.append((entry, UNSUPPORTED_IMAGE_EXTENSIONS[ext]))
                continue

            # Determine if this file is a candidate image
            is_candidate = ext in registered_exts
            if not is_candidate:
                if ext == "" or ext not in KNOWN_NON_IMAGE_EXTENSIONS:
                    is_candidate = probe_image_content(entry)

            if not is_candidate:
                continue

            stem = entry.stem
            key = (current_dir, stem)
            if key not in groups_map:
                groups_map[key] = ImageGroup(directory=current_dir, stem=stem)

            group = groups_map[key]
            if ext == ".webp":
                group.webp_file = entry
            elif ext == ".avif":
                group.avif_file = entry
            else:
                group.non_modern_sources.append(entry)

        for subdir in subdirs:
            walk_dir(subdir)

    walk_dir(root_dir)
    if printed_progress:
        # Clear any inline progress line cleanly
        print("\r" + " " * 60 + "\r", end="", flush=True)
    return list(groups_map.values()), unsupported_files


def validate_existing_image(path: Path) -> tuple[bool, Optional[str]]:
    """
    Check that an existing WebP or AVIF file is non-empty and readable by Pillow.
    Returns (is_valid, error_message).
    """
    try:
        if path.stat().st_size == 0:
            return False, "File is empty (0 bytes)"
        with Image.open(path) as img:
            img.verify()
        # Re-open to ensure pixel data can actually be decoded
        with Image.open(path) as img:
            img.load()
        return True, None
    except Exception as exc:
        return False, str(exc)


def prepare_frame_for_modern_format(frame: Image.Image) -> Image.Image:
    """
    Normalize image mode while preserving transparency and grayscale where possible.
    Never replaces transparent backgrounds with solid colors.
    """
    has_alpha = (
        frame.mode in ("RGBA", "LA", "PA", "RGBa")
        or (frame.mode == "P" and "transparency" in frame.info)
        or getattr(frame, "has_transparency_data", False)
    )

    if has_alpha:
        if frame.mode != "RGBA":
            return frame.convert("RGBA")
        return frame

    if frame.mode in ("RGB", "L"):
        return frame

    # Convert CMYK, 1-bit, P (opaque), YCbCr, etc. to RGB
    return frame.convert("RGB")


def extract_frames_and_metadata(
    img: Image.Image,
    rel_path: str,
) -> tuple[list[Image.Image], dict]:
    """
    Extract frames (handling EXIF orientation, animations, multi-page TIFF, and ICO)
    along with animation/profile metadata.
    """
    n_frames = getattr(img, "n_frames", 1)
    is_animated = getattr(img, "is_animated", False)
    img_format = (img.format or "").upper()
    icc_profile = img.info.get("icc_profile")

    # Handle multi-resolution ICO explicitly
    if img_format == "ICO":
        sizes = img.info.get("sizes") or set()
        if len(sizes) > 1:
            largest = max(sizes, key=lambda s: s[0] * s[1])
            if img.size != largest:
                img.size = largest
            frame = ImageOps.exif_transpose(img.copy())
            frame = prepare_frame_for_modern_format(frame)
            print(
                f"  [INFO] {rel_path}: Multi-resolution ICO ({len(sizes)} sizes); "
                f"converting largest resolution ({frame.width}x{frame.height})"
            )
            return [frame], {"animated": False, "icc_profile": icc_profile}

    # Handle multi-page TIFF explicitly
    if img_format == "TIFF" and n_frames > 1:
        print(
            f"  [WARNING] {rel_path}: Multi-page TIFF ({n_frames} pages); "
            "converting page 1 only (remaining pages are not combined into an animation)"
        )
        img.seek(0)
        frame = ImageOps.exif_transpose(img.copy())
        frame = prepare_frame_for_modern_format(frame)
        return [frame], {"animated": False, "icc_profile": icc_profile}

    # Handle animated formats (GIF, animated WebP, APNG, animated AVIF, etc.)
    if is_animated or n_frames > 1:
        frames: list[Image.Image] = []
        durations: list[int] = []
        loop = img.info.get("loop", 0)

        for raw_frame in ImageSequence.Iterator(img):
            duration = raw_frame.info.get("duration", img.info.get("duration", 100))
            if not isinstance(duration, int) or duration <= 0:
                duration = 100
            durations.append(duration)
            transposed = ImageOps.exif_transpose(raw_frame.copy())
            frames.append(prepare_frame_for_modern_format(transposed))

        return frames, {
            "animated": True,
            "durations": durations,
            "loop": loop,
            "icc_profile": icc_profile,
        }

    # Single-frame image
    transposed = ImageOps.exif_transpose(img)
    prepared = prepare_frame_for_modern_format(transposed)
    return [prepared], {"animated": False, "icc_profile": icc_profile}


def save_image_safely(
    frames: list[Image.Image],
    meta: dict,
    target_path: Path,
    target_format: str,
    config: ConversionConfig,
) -> tuple[bool, Optional[str]]:
    """
    Save image(s) to a temporary file, validate the result, and atomically move
    into target_path. Never overwrites target_path unless config.overwrite is True.
    """
    if target_path.exists() and not config.overwrite:
        return False, "Target file already exists"

    save_kwargs: dict = {"format": target_format}
    if target_format == "WEBP":
        save_kwargs["quality"] = config.webp_quality
        save_kwargs["method"] = config.webp_method
        if config.lossless_webp:
            save_kwargs["lossless"] = True
    elif target_format == "AVIF":
        save_kwargs["quality"] = config.avif_quality
        save_kwargs["speed"] = config.avif_speed

    if meta.get("icc_profile"):
        save_kwargs["icc_profile"] = meta["icc_profile"]

    is_animated = bool(meta.get("animated")) and len(frames) > 1
    if is_animated:
        save_kwargs["save_all"] = True
        save_kwargs["append_images"] = frames[1:]
        save_kwargs["duration"] = meta["durations"]
        save_kwargs["loop"] = meta.get("loop", 0)

    tmp_path: Optional[Path] = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=target_path.parent,
            prefix=f".{target_path.stem}_",
            suffix=f".tmp{target_path.suffix}",
            delete=False,
        ) as tmp_file:
            tmp_path = Path(tmp_file.name)

        try:
            frames[0].save(tmp_path, **save_kwargs)
        except TypeError:
            # Fallback if a specific Pillow build rejects icc_profile or optional kwarg
            save_kwargs.pop("icc_profile", None)
            frames[0].save(tmp_path, **save_kwargs)

        # Validate written file before moving to final destination
        if not tmp_path.exists() or tmp_path.stat().st_size == 0:
            return False, "Generated output file is empty"

        with Image.open(tmp_path) as check_img:
            check_img.load()
            if is_animated and getattr(check_img, "n_frames", 1) < len(frames):
                return (
                    False,
                    f"Encoder saved only {getattr(check_img, 'n_frames', 1)}/{len(frames)} animation frames",
                )

        if target_path.exists() and not config.overwrite:
            return False, "Target file already exists"

        os.replace(tmp_path, target_path)
        tmp_path = None
        return True, None

    except OSError as exc:
        return False, f"I/O or disk space error: {exc}"
    except Exception as exc:
        return False, str(exc)
    finally:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def process_group(
    group: ImageGroup,
    index: int,
    total: int,
    config: ConversionConfig,
    stats: ConversionStats,
) -> None:
    """Process a single (directory, stem) image group."""
    # Check naming conflict among multiple non-modern originals (e.g. photo.jpg + photo.png)
    if len(group.non_modern_sources) > 1:
        rel_dir = safe_relpath(group.directory, config.root_dir)
        names = ", ".join(p.name for p in group.non_modern_sources)
        print(f"[{index}/{total}] Conflict in {rel_dir}: {names}")
        print(
            f"  [WARNING] Naming conflict detected for base name '{group.stem}' "
            f"({names}). Skipping to avoid overwriting or misassociating outputs."
        )
        stats.naming_conflicts += 1
        return

    # Determine the authoritative source image
    if len(group.non_modern_sources) == 1:
        source_path = group.non_modern_sources[0]
    elif group.webp_file is not None and group.avif_file is None:
        source_path = group.webp_file
    elif group.avif_file is not None and group.webp_file is None:
        source_path = group.avif_file
    else:
        # Both .webp and .avif exist with no separate original PNG/JPG
        assert group.webp_file is not None and group.avif_file is not None
        rel_webp = safe_relpath(group.webp_file, config.root_dir)
        print(f"[{index}/{total}] Processing {rel_webp} (+ {group.avif_file.name})")
        for existing, label in ((group.webp_file, "WebP"), (group.avif_file, "AVIF")):
            valid, err = validate_existing_image(existing)
            if valid:
                print(f"  [SKIPPED] {label} already exists")
                stats.outputs_skipped += 1
            else:
                print(f"  [WARNING] Existing {existing.name} is invalid/corrupted: {err}")
                stats.failed_conversions += 1
        return

    rel_source = safe_relpath(source_path, config.root_dir)
    print(f"[{index}/{total}] Processing {rel_source}")

    try:
        orig_size = source_path.stat().st_size
    except OSError as exc:
        print(f"  [ERROR] Unable to read file metadata: {exc}")
        stats.failed_conversions += 1
        return

    stats.total_original_size += orig_size

    target_webp = group.webp_file or (group.directory / f"{group.stem}.webp")
    target_avif = group.avif_file or (group.directory / f"{group.stem}.avif")

    want_webp = not config.avif_only
    want_avif = not config.webp_only

    # Never overwrite the file being used as the original source
    is_webp_source = source_path.resolve() == target_webp.resolve()
    is_avif_source = source_path.resolve() == target_avif.resolve()

    do_webp = False
    do_avif = False

    if want_webp:
        if is_webp_source:
            print("  [SKIPPED] WebP is the source image")
            stats.outputs_skipped += 1
        elif target_webp.exists() and not config.overwrite:
            valid, err = validate_existing_image(target_webp)
            if valid:
                print("  [SKIPPED] WebP already exists")
                stats.outputs_skipped += 1
            else:
                print(
                    f"  [WARNING] Existing {target_webp.name} is invalid/incomplete ({err}); "
                    "skipping (use --overwrite to regenerate)"
                )
                stats.failed_conversions += 1
        else:
            do_webp = True

    if want_avif:
        if is_avif_source:
            print("  [SKIPPED] AVIF is the source image")
            stats.outputs_skipped += 1
        elif target_avif.exists() and not config.overwrite:
            valid, err = validate_existing_image(target_avif)
            if valid:
                print("  [SKIPPED] AVIF already exists")
                stats.outputs_skipped += 1
            else:
                print(
                    f"  [WARNING] Existing {target_avif.name} is invalid/incomplete ({err}); "
                    "skipping (use --overwrite to regenerate)"
                )
                stats.failed_conversions += 1
        else:
            do_avif = True

    if not do_webp and not do_avif:
        return

    # Open and decode source image once for both conversions
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(source_path) as img:
                img.load()
                frames, meta = extract_frames_and_metadata(img, rel_source)
    except (Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        print(f"  [ERROR] Image exceeds safe pixel limit (decompression bomb protection): {exc}")
        stats.failed_conversions += 1
        return
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        print(f"  [ERROR] Unable to read image: {exc}")
        stats.failed_conversions += 1
        return
    except Exception as exc:
        print(f"  [ERROR] Unexpected error reading image: {exc}")
        stats.failed_conversions += 1
        return

    if config.dry_run:
        if do_webp:
            action = "overwrite" if target_webp.exists() else "create"
            print(f"  [DRY-RUN] Would {action} {target_webp.name}")
        if do_avif:
            action = "overwrite" if target_avif.exists() else "create"
            print(f"  [DRY-RUN] Would {action} {target_avif.name}")
        return

    # Perform conversions
    if do_webp:
        ok, err = save_image_safely(frames, meta, target_webp, "WEBP", config)
        if ok:
            out_size = target_webp.stat().st_size
            stats.webp_created += 1
            stats.total_webp_size += out_size
            stats.comparable_orig_for_webp += orig_size
            print(
                f"  [SUCCESS] {target_webp.name} | "
                f"{format_size(orig_size)} -> {format_size(out_size)}"
            )
        else:
            print(f"  [ERROR] Failed to create {target_webp.name}: {err}")
            stats.failed_conversions += 1

    if do_avif:
        ok, err = save_image_safely(frames, meta, target_avif, "AVIF", config)
        if ok:
            out_size = target_avif.stat().st_size
            stats.avif_created += 1
            stats.total_avif_size += out_size
            stats.comparable_orig_for_avif += orig_size
            print(
                f"  [SUCCESS] {target_avif.name} | "
                f"{format_size(orig_size)} -> {format_size(out_size)}"
            )
        else:
            print(f"  [ERROR] Failed to create {target_avif.name}: {err}")
            stats.failed_conversions += 1


def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    """Parse and validate optional command-line arguments."""
    parser = argparse.ArgumentParser(
        description="Universal Recursive Image Converter (WebP + AVIF)",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument(
        "--webp-quality",
        type=int,
        default=None,
        help=f"WebP encoding quality (0-100). Default: {DEFAULT_WEBP_QUALITY}.",
    )
    parser.add_argument(
        "--avif-quality",
        type=int,
        default=None,
        help=f"AVIF encoding quality (0-100). Default: {DEFAULT_AVIF_QUALITY}.",
    )
    parser.add_argument(
        "--no-prompt",
        action="store_true",
        help="Skip interactive clarity/quality prompts and use defaults.",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        default=OVERWRITE_EXISTING,
        help="Safely regenerate existing converted WebP/AVIF outputs (never overwrites source).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview conversions without creating or modifying any files.",
    )
    parser.add_argument(
        "--webp-only",
        action="store_true",
        help="Generate only WebP images.",
    )
    parser.add_argument(
        "--avif-only",
        action="store_true",
        help="Generate only AVIF images.",
    )
    parser.add_argument(
        "--lossless-webp",
        action="store_true",
        default=LOSSLESS_WEBP,
        help="Enable lossless WebP encoding.",
    )
    parser.add_argument(
        "--no-recursive",
        action="store_true",
        help="Scan only the root directory without descending into subdirectories.",
    )
    parser.add_argument(
        "--no-auto-install",
        action="store_true",
        help="Disable automatic installation of missing Python dependencies.",
    )

    args = parser.parse_args(argv)

    if args.webp_only and args.avif_only:
        parser.error("--webp-only and --avif-only cannot be used together.")
    if args.webp_quality is not None and not (0 <= args.webp_quality <= 100):
        parser.error("--webp-quality must be between 0 and 100.")
    if args.avif_quality is not None and not (0 <= args.avif_quality <= 100):
        parser.error("--avif-quality must be between 0 and 100.")

    return args


def prompt_quality(label: str, default: int) -> int:
    """Prompt the user interactively for output clarity/quality (0-100)."""
    while True:
        raw = input(f"Enter {label} clarity/quality (0-100) [default {default}]: ").strip()
        if raw == "":
            return default
        if raw.endswith("%"):
            raw = raw[:-1].strip()
        try:
            value = int(raw)
        except ValueError:
            print("  Invalid input. Please enter a whole number between 0 and 100.")
            continue
        if 0 <= value <= 100:
            return value
        print("  Out of range. Please enter a value between 0 and 100.")


def print_banner(config: ConversionConfig) -> None:
    """Display active conversion configuration."""
    print(f"Root directory     : {config.root_dir}")
    print(f"Recursive scanning : {'Enabled' if config.recursive else 'Disabled'}")
    if not config.avif_only:
        webp_mode = "Lossless" if config.lossless_webp else f"Quality {config.webp_quality}"
        print(f"WebP settings      : {webp_mode}, Method {config.webp_method}")
    if not config.webp_only:
        print(f"AVIF settings      : Quality {config.avif_quality}, Speed {config.avif_speed}")
    print(f"Overwrite existing : {'Enabled' if config.overwrite else 'Disabled'}")
    if config.dry_run:
        print("Mode               : DRY RUN (no files will be written)")
    print()


def print_summary(stats: ConversionStats, elapsed: float, dry_run: bool) -> None:
    """Display final conversion summary."""
    print()
    print("=" * 60)
    print("                  CONVERSION COMPLETE")
    print("=" * 60)
    print()
    print(f"Directories scanned : {stats.directories_scanned}")
    print(f"Source images       : {stats.source_images}")
    print()
    print(f"WebP created        : {stats.webp_created}")
    print(f"AVIF created        : {stats.avif_created}")
    print(f"Outputs skipped     : {stats.outputs_skipped}")
    print(f"Unsupported images  : {stats.unsupported_images}")
    print(f"Failed conversions  : {stats.failed_conversions}")
    print(f"Naming conflicts    : {stats.naming_conflicts}")
    print()
    print(f"Original size       : {format_size(stats.total_original_size)}")
    print(f"WebP size           : {format_size(stats.total_webp_size)}")
    print(f"AVIF size           : {format_size(stats.total_avif_size)}")
    print()

    webp_red = calc_reduction_pct(stats.comparable_orig_for_webp, stats.total_webp_size)
    avif_red = calc_reduction_pct(stats.comparable_orig_for_avif, stats.total_avif_size)
    print(f"WebP size reduction : {f'{webp_red:.2f}%' if webp_red is not None else 'N/A'}")
    print(f"AVIF size reduction : {f'{avif_red:.2f}%' if avif_red is not None else 'N/A'}")
    print()
    print(f"Execution time      : {elapsed:.2f} seconds")
    print()
    if dry_run:
        print("Dry run complete. No files were created or modified.")
    else:
        print("Original images have been preserved.")
    print("=" * 60)


def main(argv: Optional[list[str]] = None) -> int:
    """Main entry point."""
    args = parse_args(argv)
    script_path = Path(__file__).resolve()
    root_dir = script_path.parent

    bootstrap_rc = bootstrap_dependencies(args, script_path)
    if bootstrap_rc is not None:
        return bootstrap_rc

    interactive = (
        sys.stdin is not None
        and sys.stdin.isatty()
        and not args.no_prompt
    )

    try:
        if args.webp_quality is not None:
            webp_quality = args.webp_quality
        elif interactive and not args.avif_only and not args.lossless_webp:
            webp_quality = prompt_quality("WebP", DEFAULT_WEBP_QUALITY)
        else:
            webp_quality = DEFAULT_WEBP_QUALITY

        if args.avif_quality is not None:
            avif_quality = args.avif_quality
        elif interactive and not args.webp_only:
            avif_quality = prompt_quality("AVIF", DEFAULT_AVIF_QUALITY)
        else:
            avif_quality = DEFAULT_AVIF_QUALITY
    except (KeyboardInterrupt, EOFError):
        print("\n[CANCELLED] Execution cancelled before starting.")
        return 130

    config = ConversionConfig(
        root_dir=root_dir,
        webp_quality=webp_quality,
        avif_quality=avif_quality,
        overwrite=args.overwrite,
        dry_run=args.dry_run,
        webp_only=args.webp_only,
        avif_only=args.avif_only,
        lossless_webp=args.lossless_webp,
        recursive=not args.no_recursive,
    )

    print_banner(config)

    # Warn if disk space is critically low (< 50 MB)
    try:
        free_bytes = shutil.disk_usage(root_dir).free
        if free_bytes < 50 * 1024 * 1024:
            print(f"[WARNING] Low disk space detected: {format_size(free_bytes)} free.\n")
    except OSError:
        pass

    start_time = time.perf_counter()
    stats = ConversionStats()

    print("[SCANNING] Searching for images recursively..." if config.recursive else "[SCANNING] Searching root directory...")
    registered_exts = get_registered_extensions()
    groups, unsupported_files = scan_directories(
        root_dir=root_dir,
        recursive=config.recursive,
        registered_exts=registered_exts,
        stats=stats,
        script_path=script_path,
    )

    # Auto-install pillow-heif only when HEIC/HEIF files are actually present
    if any(p.suffix.lower() in HEIF_EXTENSIONS for p, _ in unsupported_files):
        if try_auto_install_heif(args):
            stats = ConversionStats()
            registered_exts = get_registered_extensions()
            groups, unsupported_files = scan_directories(
                root_dir=root_dir,
                recursive=config.recursive,
                registered_exts=registered_exts,
                stats=stats,
                script_path=script_path,
            )

    stats.source_images = sum(
        len(g.non_modern_sources)
        if g.non_modern_sources
        else (1 if (g.webp_file or g.avif_file) else 0)
        for g in groups
    )
    stats.unsupported_images = len(unsupported_files)

    print(f"Found {stats.source_images} source image(s) across {stats.directories_scanned} director{'y' if stats.directories_scanned == 1 else 'ies'}.")
    if unsupported_files:
        print(f"Detected {len(unsupported_files)} unsupported image file(s):")
        for u_path, reason in unsupported_files:
            print(f"  [UNSUPPORTED] {safe_relpath(u_path, root_dir)}: {reason}")
    print()

    try:
        total_groups = len(groups)
        for idx, group in enumerate(groups, start=1):
            process_group(group, idx, total_groups, config, stats)
    except KeyboardInterrupt:
        print("\n[INTERRUPTED] Execution cancelled by user. Partial results:")
        elapsed = time.perf_counter() - start_time
        print_summary(stats, elapsed, config.dry_run)
        return 130

    elapsed = time.perf_counter() - start_time
    print_summary(stats, elapsed, config.dry_run)
    return 0


if __name__ == "__main__":
    sys.exit(main())
