#!/usr/bin/env python3
"""Builds the release zip that Encore installs: dist/usdb-<version>.zip, and next to it
dist/usdb-<version>.zip.sha256 (the checksum a plugin repository lists, doc-31).

    python3 scripts/package.py [--out-dir DIR] [--expect-version X.Y.Z]

The version in plugin.toml, pyproject.toml and uv.lock must agree, and with --expect-version (the
release workflow passes the tag) match it too. The same sources always give the same zip, byte for byte.

The zip contains:
  - plugin.toml
  - icon.png (square PNG, at least 256x256 px)
  - pyproject.toml
  - uv.lock
  - .python-version
  - README.md
  - LICENSE
  - src/ (recursively, without __pycache__)
"""

from __future__ import annotations

import argparse
import hashlib
import sys
import tomllib
import zipfile
from pathlib import Path
from typing import Any

REQUIRED_FILES = [
    "plugin.toml",
    "icon.png",
    "pyproject.toml",
    "uv.lock",
    ".python-version",
    "README.md",
    "LICENSE",
]

# Every entry gets this time and these permissions, so the zip doesn't depend on the checkout.
ZIP_DATE_TIME = (1980, 1, 1, 0, 0, 0)
ZIP_FILE_MODE = 0o644


def read_versions(project_root: Path) -> dict[str, str | None]:
    """The plugin's version as plugin.toml, pyproject.toml and uv.lock each give it."""

    def load(name: str) -> dict[str, Any]:
        with (project_root / name).open("rb") as f:
            return tomllib.load(f)

    pyproject = load("pyproject.toml")
    name = pyproject.get("project", {}).get("name")
    locked = next(
        (p for p in load("uv.lock").get("package", []) if p.get("name") == name),
        {},
    )
    return {
        "plugin.toml": load("plugin.toml").get("plugin", {}).get("version"),
        "pyproject.toml": pyproject.get("project", {}).get("version"),
        "uv.lock": locked.get("version"),
    }


def check_versions(project_root: Path, expected: str | None = None) -> str:
    """The plugin's version, once plugin.toml, pyproject.toml, uv.lock (and `expected`) agree."""
    versions = read_versions(project_root)
    version = versions["plugin.toml"]
    if not version or not isinstance(version, str):
        raise ValueError("Missing or invalid 'plugin.version' in plugin.toml")
    if any(v != version for v in versions.values()):
        found = ", ".join(f"{k} {v}" for k, v in versions.items())
        raise ValueError(f"Versions disagree: {found}. Run `uv lock` after changing them.")
    if expected is not None and expected != version:
        raise ValueError(f"Expected version {expected}, but the plugin is {version}")
    return version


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


def package(
    root_dir: Path | None = None,
    out_dir: Path | None = None,
    expect_version: str | None = None,
) -> Path:
    """Build the plugin zip package and its .sha256 file, and return the zip's path."""
    project_root = (root_dir or Path(__file__).resolve().parent.parent).resolve()
    target_dist = (out_dir or (project_root / "dist")).resolve()
    target_dist.mkdir(parents=True, exist_ok=True)

    manifest_path = project_root / "plugin.toml"
    if not manifest_path.is_file():
        raise FileNotFoundError(f"Manifest not found: {manifest_path}")

    with manifest_path.open("rb") as f:
        manifest = tomllib.load(f)

    plugin_info = manifest.get("plugin", {})
    version = check_versions(project_root, expect_version)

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

    files = [project_root / name for name in REQUIRED_FILES]
    files += [
        f
        for f in sorted(src_dir.rglob("*"))
        if f.is_file() and "__pycache__" not in f.parts and f.suffix != ".pyc"
    ]

    with zipfile.ZipFile(zip_path, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for file_path in files:
            info = zipfile.ZipInfo(file_path.relative_to(project_root).as_posix(), ZIP_DATE_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = ZIP_FILE_MODE << 16
            zf.writestr(info, file_path.read_bytes())

    digest = hashlib.sha256(zip_path.read_bytes()).hexdigest()
    sha_path = zip_path.with_name(zip_path.name + ".sha256")
    sha_path.write_text(f"{digest}  {zip_path.name}\n", encoding="utf-8")

    print(f"Created {zip_path} ({zip_path.stat().st_size} bytes, sha256 {digest})")
    return zip_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Package the USDB plugin for Encore.")
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=None,
        help="Directory to place the output zip in (default: dist/)",
    )
    parser.add_argument(
        "--expect-version",
        default=None,
        help="Fail unless the plugin's version is this one (the release tag without its v)",
    )
    args = parser.parse_args(argv)

    try:
        package(out_dir=args.out_dir, expect_version=args.expect_version)
    except Exception as e:
        print(f"Error packaging plugin: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
