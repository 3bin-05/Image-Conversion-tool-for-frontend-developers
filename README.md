# Universal Recursive Image Converter (WebP + AVIF)

![Python](https://img.shields.io/badge/Python-3.9%2B-blue?logo=python&logoColor=white)
![Zero Config](https://img.shields.io/badge/Setup-Zero%20Config%20%2F%20Auto--Install-brightgreen)
![Formats](https://img.shields.io/badge/Output-WebP%20%2B%20AVIF-orange)
![License](https://img.shields.io/badge/License-MIT-lightgrey)

A **self-configuring, single-file Python tool** (`image_converter.py`) that recursively scans any folder you place it in and converts all supported raster images into optimized **WebP (`.webp`)** and **AVIF (`.avif`)** formats — while keeping every original image completely untouched.

No `requirements.txt`, no virtual environment setup, and no manual `pip install` required. Just drop `image_converter.py` into a directory and run it.

---

## Highlights

- **Self-Configuring Startup** — Automatically checks for `Pillow` (and `pillow-heif` on demand if `.heic`/`.heif` files are found) and installs missing dependencies into the active Python environment (or an isolated user-local venv on externally managed systems).
- **Zero-Config Directory Detection** — Uses `Path(__file__).resolve().parent` to scan the script's own folder and all nested subdirectories automatically.
- **Fast Recursive Scanning** — Powered by `os.scandir()` and 16-byte magic-header pre-checks; skips VCS and dependency folders (`.git`, `node_modules`, `__pycache__`, `.venv`, etc.) and avoids symlink loops.
- **Interactive Clarity Prompt** — Prompts you for WebP and AVIF quality (`0–100`, default `100`) on interactive runs, or accepts CLI flags for automation.
- **Non-Destructive & Idempotent** — Writes to temporary files, validates with Pillow, and moves atomically. Never deletes, renames, or overwrites original images, and skips already-converted valid outputs on repeat runs.
- **Preserves Quality & Metadata** — Retains original resolution, aspect ratio, alpha transparency, EXIF orientation, ICC color profiles, and animation frames (GIF, animated WebP, APNG).
- **Smart Conflict & Edge-Case Handling** — Detects filename conflicts (e.g., `photo.jpg` + `photo.png`), handles existing `.webp`/`.avif` files intelligently, and clearly reports corrupted or unsupported files (`.svg`, camera RAW).

---

## Quick Start

1. **Ensure Python 3.9+ is installed** on Windows, macOS, or Linux.
2. **Copy `image_converter.py`** into any folder containing images.
3. **Run the script:**

```bash
python image_converter.py
```

On Windows, if `python` is not on your `PATH`, use the Python Launcher:

```bash
py image_converter.py
```

On first run, the script automatically verifies/installs `Pillow`, asks for your preferred WebP and AVIF clarity (`0–100`, press **Enter** for `100`), scans all subdirectories, and generates `.webp` and `.avif` files right next to each original image.

---

## Supported Formats

| Category | Formats |
| --- | --- |
| **Inputs** | `JPG`, `JPEG`, `PNG`, `BMP`, `TIFF`/`TIF`, `GIF`, `ICO`, `TGA`, `DDS`, `PPM`, `PGM`, `PBM`, `WebP`, `AVIF`, plus `HEIC`/`HEIF` (auto-installs `pillow-heif` when detected) |
| **Outputs** | `WebP (.webp)` and `AVIF (.avif)` |
| **Reported as Unsupported** | Vector (`SVG`, `SVGZ`, `AI`) and Camera RAW (`CR2`, `CR3`, `NEF`, `ARW`, `DNG`, `RAW`, `ORF`, `RW2`, `PEF`, `SR2`, `RAF`) |

---

## CLI Options

All options are optional — the script works out of the box with no arguments.

| Flag | Description | Default |
| --- | --- | --- |
| `--webp-quality <0-100>` | WebP encoding quality (skips WebP prompt) | `100` |
| `--avif-quality <0-100>` | AVIF encoding quality (skips AVIF prompt) | `100` |
| `--no-prompt` | Skip interactive clarity prompts and use defaults | `False` |
| `--overwrite` | Safely regenerate existing WebP/AVIF outputs (never overwrites source) | `False` |
| `--dry-run` | Preview conversions without installing packages or writing files | `False` |
| `--webp-only` | Generate only WebP images | `False` |
| `--avif-only` | Generate only AVIF images | `False` |
| `--lossless-webp` | Enable lossless WebP encoding | `False` |
| `--no-recursive` | Scan only the root directory | `False` |
| `--no-auto-install` | Disable automatic installation of missing dependencies | `False` |
| `--help` | Show usage instructions and exit | — |

### Examples

```bash
# Run with custom quality (non-interactive for those formats)
python image_converter.py --webp-quality 95 --avif-quality 85

# Run non-interactively with default 100% quality
python image_converter.py --no-prompt

# Preview what would be converted without writing any files
python image_converter.py --dry-run

# Regenerate existing WebP/AVIF outputs
python image_converter.py --overwrite

# Generate lossless WebP only, without descending into subfolders
python image_converter.py --webp-only --lossless-webp --no-recursive
```

---

## Safety Guarantees

- **Original files are never modified, moved, renamed, or deleted.**
- **Atomic writes:** Outputs are written to hidden temporary files, verified with Pillow, and atomically moved into place.
- **No duplicate extensions:** Never creates `image.webp.webp` or `image.avif.avif`.
- **Naming conflict protection:** If two originals share the same base name in one folder (e.g., `banner.jpg` and `banner.png`), the script warns and skips them instead of guessing.
- **Decompression bomb protection:** Keeps Pillow's built-in pixel safety limit active.

---

## License

This project is licensed under the **MIT License** — see the [LICENSE](LICENSE) file for details.
