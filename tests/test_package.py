"""Tests for plugin packaging (doc-31 "Package", "Manifest", "Icon"; docs/plan.md)."""

from __future__ import annotations

import hashlib
import re
import shutil
import subprocess
import sys
import tomllib
import zipfile
from pathlib import Path

import pytest

from scripts.package import check_versions, package, validate_icon
from tests.fake_host import FakeHost

SEMVER_REGEX = re.compile(
    r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(?:-((?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*)"
    r"(?:\.(?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*))*))?"
    r"(?:\+([0-9a-zA-Z-]+(?:\.[0-9a-zA-Z-]+)*))?$"
)

PLUGIN_ID_REGEX = re.compile(r"^[a-z][a-z0-9-]{1,31}$")

REPO_ROOT = Path(__file__).resolve().parent.parent


def zip_name() -> str:
    """dist/<id>-<version>.zip, as plugin.toml gives them."""
    plugin = tomllib.loads((REPO_ROOT / "plugin.toml").read_text(encoding="utf-8"))["plugin"]
    return f"{plugin['id']}-{plugin['version']}.zip"


def test_validate_icon(tmp_path: Path) -> None:
    """Icon must be square PNG, at least 256x256 px, and at most 1 MB."""
    repo_root = Path(__file__).resolve().parent.parent
    icon_path = repo_root / "icon.png"
    assert icon_path.is_file(), "icon.png must exist in repo root"

    # Should not raise
    validate_icon(icon_path)

    # Corrupt icon tests
    bad_file = tmp_path / "bad.png"
    bad_file.write_bytes(b"not a png file")
    with pytest.raises(ValueError, match="Icon must be a valid PNG"):
        validate_icon(bad_file)


def test_package_creates_valid_zip(tmp_path: Path) -> None:
    """Packaging creates dist/usdb-<version>.zip with required files at top level."""
    repo_root = Path(__file__).resolve().parent.parent
    zip_path = package(root_dir=repo_root, out_dir=tmp_path)

    assert zip_path.is_file()
    assert zip_path.name == zip_name()

    with zipfile.ZipFile(zip_path, "r") as zf:
        namelist = zf.namelist()

        # Top level files
        assert "plugin.toml" in namelist
        assert "icon.png" in namelist
        assert "pyproject.toml" in namelist
        assert "uv.lock" in namelist
        assert ".python-version" in namelist
        assert "README.md" in namelist
        assert "LICENSE" in namelist

        # Source files
        assert "src/usdb_plugin/__init__.py" in namelist
        assert "src/usdb_plugin/__main__.py" in namelist
        assert "src/usdb_plugin/methods.py" in namelist

        # No pycache or git files
        assert not any("__pycache__" in name for name in namelist)
        assert not any(name.endswith(".pyc") for name in namelist)
        assert not any(".git" in name for name in namelist)
        assert not any(name.startswith("/") or ".." in name for name in namelist)


def test_doc31_manifest_and_zip_rules(tmp_path: Path) -> None:
    """Zip contents satisfy Encore doc-31 rules (manifest, icon, paths)."""
    repo_root = Path(__file__).resolve().parent.parent
    zip_path = package(root_dir=repo_root, out_dir=tmp_path)

    with zipfile.ZipFile(zip_path, "r") as zf:
        # Check security of paths (doc-31 Pass 1 checks)
        for name in zf.namelist():
            assert not name.startswith("/"), f"Absolute path found: {name}"
            assert not name.startswith("\\"), f"Absolute path found: {name}"
            assert ".." not in name.split("/"), f"Traversal segment found: {name}"
            assert ".." not in name.split("\\"), f"Traversal segment found: {name}"

        # Manifest checks
        manifest_bytes = zf.read("plugin.toml")
        manifest = tomllib.loads(manifest_bytes.decode("utf-8"))

        assert manifest.get("api") == 1, "API version must be 1"

        plugin = manifest.get("plugin", {})
        assert PLUGIN_ID_REGEX.match(plugin.get("id", "")), "Invalid plugin id"
        assert 1 <= len(plugin.get("name", "")) <= 40, "Invalid plugin name length"
        assert SEMVER_REGEX.match(plugin.get("version", "")), "Version must be semver"
        assert plugin.get("icon") == "icon.png", "icon should point to icon.png"

        # Icon validation from zip
        icon_bytes = zf.read("icon.png")
        assert len(icon_bytes) <= 1_048_576, "Icon exceeds 1 MB"
        assert icon_bytes[:8] == b"\x89PNG\r\n\x1a\n", "Icon must be a PNG"
        w = int.from_bytes(icon_bytes[16:20], byteorder="big")
        h = int.from_bytes(icon_bytes[20:24], byteorder="big")
        assert w == h and w >= 256, f"Icon must be square >= 256px, got {w}x{h}"

        # Run entries
        assert "run" in manifest, "Manifest must have [run] section"
        assert len(manifest["run"]) >= 1, "At least one run entry required"
        for key, entry in manifest["run"].items():
            cmd = entry.get("command")
            assert isinstance(cmd, str) and cmd, f"Run entry '{key}' must have command"
            if "/" in cmd:
                assert not cmd.startswith("/"), "Run command must not be absolute"
                assert ".." not in cmd, "Run command must not traverse"


def test_cli_package(tmp_path: Path) -> None:
    """Running scripts/package.py via CLI works and outputs zip."""
    out_dir = tmp_path / "cli_dist"
    res = subprocess.run(
        [sys.executable, "scripts/package.py", "--out-dir", str(out_dir)],
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, res.stderr
    assert (out_dir / zip_name()).is_file()


def test_package_is_reproducible_and_writes_its_checksum(tmp_path: Path) -> None:
    """The same sources give the same zip byte for byte, and the .sha256 file names its hash."""
    first = package(root_dir=REPO_ROOT, out_dir=tmp_path / "a")
    second = package(root_dir=REPO_ROOT, out_dir=tmp_path / "b")
    assert first.read_bytes() == second.read_bytes()

    sha_line = (tmp_path / "a" / f"{first.name}.sha256").read_text(encoding="utf-8")
    assert sha_line == f"{hashlib.sha256(first.read_bytes()).hexdigest()}  {first.name}\n"


def test_versions_must_agree_and_match_the_release_tag(tmp_path: Path) -> None:
    """plugin.toml, pyproject.toml and uv.lock carry one version; the tag must name it too."""
    version = check_versions(REPO_ROOT)
    assert check_versions(REPO_ROOT, expected=version) == version
    with pytest.raises(ValueError, match="Expected version"):
        check_versions(REPO_ROOT, expected=version + "-not-this")

    for name in ("plugin.toml", "pyproject.toml", "uv.lock"):
        shutil.copy(REPO_ROOT / name, tmp_path / name)
    manifest = tmp_path / "plugin.toml"
    manifest.write_text(
        manifest.read_text(encoding="utf-8").replace(f'version = "{version}"', 'version = "9.9.9"'),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="Versions disagree"):
        check_versions(tmp_path)


@pytest.mark.asyncio
async def test_unpack_fresh_sync_and_initialize(tmp_path: Path) -> None:
    """Unpacking zip somewhere fresh: uv sync and initialize work with no other files."""
    repo_root = Path(__file__).resolve().parent.parent
    zip_path = package(root_dir=repo_root, out_dir=tmp_path)

    unpack_dir = tmp_path / "fresh_plugin"
    unpack_dir.mkdir()

    with zipfile.ZipFile(zip_path, "r") as zf:
        zf.extractall(unpack_dir)

    # Run uv sync --frozen inside the unpacked directory with only managed Python
    sync_res = subprocess.run(
        ["uv", "sync", "--frozen", "--python-preference", "only-managed"],
        cwd=unpack_dir,
        capture_output=True,
        text=True,
    )
    assert sync_res.returncode == 0, f"uv sync failed:\n{sync_res.stderr}\n{sync_res.stdout}"

    # Start FakeHost using the unpacked directory and verify initialize
    async with FakeHost(plugin_dir=unpack_dir) as host:
        init_res = await host.initialize(tools={"ffmpeg": "ffmpeg"})
        assert init_res.get("api") == 1
        assert "readiness" in init_res
        # Clean shutdown
        ret = await host.shutdown()
        assert ret == 0


def test_readme_covers_required_topics() -> None:
    """README must cover uv per OS, ffmpeg from Encore, installing zip, accounts, and cleanup."""
    repo_root = Path(__file__).resolve().parent.parent
    readme_path = repo_root / "README.md"
    assert readme_path.is_file(), "README.md must exist"

    text = readme_path.read_text(encoding="utf-8")

    # UV installation per OS
    assert "uv" in text
    assert "macOS" in text or "macos" in text.lower()
    assert "Linux" in text or "linux" in text.lower()
    assert "Windows" in text or "windows" in text.lower()

    # ffmpeg
    assert "ffmpeg" in text
    assert "Encore" in text

    # Installing zip in Settings > Plugins
    assert "Settings" in text
    assert "Plugins" in text
    assert ".zip" in text

    # Accounts
    assert "account" in text.lower()
    assert "Username" in text or "username" in text
    assert "Password" in text or "password" in text

    # Cleanup
    assert "uv cache prune" in text
    assert "uv python uninstall" in text
