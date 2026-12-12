"""Tests for protocol generation, freshness, and OpenRPC schemas (doc-33 part 8)."""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path

import pytest

from scripts.gen_protocol import OPENRPC_PATH, PROTOCOL_PY_PATH, generate_protocol_code

EXPECTED_SCHEMAS = {
    "AppInfo",
    "CancelParams",
    "DownloadParams",
    "DownloadProgressParams",
    "DownloadResult",
    "DownloadStep",
    "InitializeParams",
    "InitializeResult",
    "LogParams",
    "OptionsApplyParams",
    "PlatformInfo",
    "PluginReadiness",
    "PluginTools",
    "RequestId",
    "SearchParams",
    "SearchResult",
    "ShutdownParams",
    "SourceResult",
}


def test_committed_openrpc_document_exists_and_records_commit() -> None:
    """The committed OpenRPC copy must exist and record the Encore commit it came from."""
    assert OPENRPC_PATH.is_file(), f"Missing OpenRPC document at {OPENRPC_PATH}"

    with open(OPENRPC_PATH, encoding="utf-8") as f:
        data = json.load(f)

    assert "x-encore-commit" in data, "OpenRPC document must record 'x-encore-commit'"
    commit = data["x-encore-commit"]
    assert isinstance(commit, str)
    assert re.match(r"^[0-9a-f]{40}$", commit), f"Invalid git commit hash: {commit}"

    schemas = data.get("components", {}).get("schemas", {})
    assert EXPECTED_SCHEMAS.issubset(schemas.keys()), (
        f"Missing schemas: {EXPECTED_SCHEMAS - set(schemas.keys())}"
    )


def test_protocol_py_freshness() -> None:
    """protocol.py must match the code regenerated from the committed OpenRPC copy."""
    assert PROTOCOL_PY_PATH.is_file(), f"Missing protocol.py at {PROTOCOL_PY_PATH}"

    with open(OPENRPC_PATH, encoding="utf-8") as f:
        openrpc_data = json.load(f)

    regenerated = generate_protocol_code(openrpc_data)
    committed = PROTOCOL_PY_PATH.read_text(encoding="utf-8")

    assert committed == regenerated, (
        "src/usdb_plugin/protocol.py is out of date with "
        "protocol/encore-plugin-protocol.openrpc.json. "
        "Run `uv run scripts/gen_protocol.py` to regenerate."
    )


def test_changing_field_name_makes_freshness_fail() -> None:
    """Modifying any field in the OpenRPC schema causes freshness check to fail."""
    with open(OPENRPC_PATH, encoding="utf-8") as f:
        openrpc_data = json.load(f)

    committed = PROTOCOL_PY_PATH.read_text(encoding="utf-8")

    # Clone and modify a field name in SourceResult
    modified_data = copy.deepcopy(openrpc_data)
    schemas = modified_data["components"]["schemas"]
    assert "SourceResult" in schemas
    props = schemas["SourceResult"]["properties"]
    assert "title" in props

    # Rename title -> song_name
    props["song_name"] = props.pop("title")
    req = schemas["SourceResult"].get("required", [])
    if "title" in req:
        req.remove("title")
        req.append("song_name")

    regenerated_modified = generate_protocol_code(modified_data)

    assert regenerated_modified != committed, (
        "Renaming a field in OpenRPC schema must alter generated protocol code"
    )
    assert "song_name" in regenerated_modified
    assert "song_name" not in committed
    assert "title: str" not in regenerated_modified


def test_all_expected_types_importable() -> None:
    """All 18 protocol types must be importable from usdb_plugin.protocol."""
    import usdb_plugin.protocol as proto

    for type_name in EXPECTED_SCHEMAS:
        assert hasattr(proto, type_name), f"Missing protocol type: {type_name}"


def test_independent_of_encore_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Freshness checks and generation must work with no ../encore repo present."""
    # Point ENCORE_DIR to an empty temp dir that is definitely not a git repo
    empty_dir = tmp_path / "nonexistent_encore"
    import scripts.gen_protocol as gp

    monkeypatch.setattr(gp, "ENCORE_DIR", empty_dir)

    # Regeneration from committed copy must succeed without reading ENCORE_DIR
    with open(OPENRPC_PATH, encoding="utf-8") as f:
        data = json.load(f)

    code = gp.generate_protocol_code(data)
    assert "class SourceResult" in code
