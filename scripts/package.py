#!/usr/bin/env python3
"""Builds the release zip that Encore installs: dist/usdb-<version>.zip.

The zip contains:
  - plugin.toml
  - icon.png (square PNG, at least 256x256 px)
  - pyproject.toml
  - uv.lock
  - .python-version
  - README.md
  - src/ (recursively, without __pycache__)
"""

from __future__ import annotations

import argparse
import sys
import tomllib
import zipfile
from pathlib import Path

REQUIRED_FILES = [
    "plugin.toml",
    "icon.png",
    "pyproject.toml",
    "uv.lock",
    ".python-version",
    "README.md",
]


def validate_icon(icon_path: Path) -> None:
    """Validate that icon.png is a square PNG of at least 256x256 px and at most 1 MB."""
    if not icon_path.is_file():
        raise FileNotFoundError(f"Icon file not found: {icon_path}")

    size = icon_path.stat().st_size
    if size > 1_048_576:
        raise ValueError(f"Icon size {size} bytes exceeds maximum allowed size of 1 MB")

    data = icon_path.read_bytes()
    if len(data) < 24 or data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("Icon must be a valid PNG image")

    width = int.from_bytes(data[16:20], byteorder="big")
    height = int.from_bytes(data[20:24], byteorder="big")
    if width != height or width < 256:
        raise ValueError(
            f"Icon must be square and at least 256x256 px (got {width}x{height} px)"
        )


def package(root_dir: Path | None = None, out_dir: Path | None = None) -> Path:
    """Build the plugin zip package and return its path."""
    project_root = (root_dir or Path(__file__).resolve().parent.parent).resolve()
    target_dist = (out_dir or (project_root / "dist")).resolve()
    target_dist.mkdir(parents=True, exist_ok=True)

    manifest_path = project_root / "plugin.toml"
    if not manifest_path.is_file():
        raise FileNotFoundError(f"Manifest not found: {manifest_path}")

    with manifest_path.open("rb") as f:
        manifest = tomllib.load(f)

    plugin_info = manifest.get("plugin", {})
    version = plugin_info.get("version")
    if not version or not isinstance(version, str):
        raise ValueError("Missing or invalid 'plugin.version' in plugin.toml")

    plugin_id = plugin_info.get("id", "usdb")

    # Validate required individual files
    for req in REQUIRED_FILES:
        req_path = project_root / req
        if not req_path.is_file():
            raise FileNotFoundError(f"Required package file missing: {req}")

    validate_icon(project_root / "icon.png")

    src_dir = project_root / "src"
    if not src_dir.is_dir():
        raise FileNotFoundError(f"Source directory missing: {src_dir}")

    zip_filename = f"{plugin_id}-{version}.zip"
    zip_path = target_dist / zip_filename

    # Build zip file deterministically
    with zipfile.ZipFile(zip_path, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for filename in REQUIRED_FILES:
            file_path = project_root / filename
            zf.write(file_path, arcname=filename)

        for src_file in sorted(src_dir.rglob("*")):
            if src_file.is_file():
                # Skip python cache files
                if "__pycache__" in src_file.parts or src_file.suffix == ".pyc":
                    continue
                rel_path = src_file.relative_to(project_root)
                zf.write(src_file, arcname=rel_path.as_posix())

    print(f"Created {zip_path} ({zip_path.stat().st_size} bytes)")
    return zip_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Package the USDB plugin for Encore.")
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=None,
        help="Directory to place the output zip in (default: dist/)",
    )
    args = parser.parse_args(argv)

    try:
        package(out_dir=args.out_dir)
    except Exception as e:
        print(f"Error packaging plugin: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
