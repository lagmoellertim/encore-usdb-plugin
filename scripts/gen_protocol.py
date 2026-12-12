#!/usr/bin/env python3
"""Generate protocol types from Encore's OpenRPC document (doc-33 part 8).

Usage:
  uv run scripts/gen_protocol.py
      Regenerates src/usdb_plugin/protocol.py from protocol/encore-plugin-protocol.openrpc.json.

  uv run scripts/gen_protocol.py --encore-ref [REF]
      Copies the OpenRPC document from ../encore at the given git ref (default: run/bd-p3.12)
      into protocol/encore-plugin-protocol.openrpc.json with x-encore-commit recorded,
      then regenerates src/usdb_plugin/protocol.py.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import warnings
from pathlib import Path
from typing import Any

from datamodel_code_generator import PythonVersion, generate
from datamodel_code_generator.enums import DataModelType, InputFileType
from datamodel_code_generator.format import Formatter

REPO_ROOT = Path(__file__).resolve().parent.parent
PROTOCOL_DIR = REPO_ROOT / "protocol"
OPENRPC_PATH = PROTOCOL_DIR / "encore-plugin-protocol.openrpc.json"
PROTOCOL_PY_PATH = REPO_ROOT / "src" / "usdb_plugin" / "protocol.py"
ENCORE_DIR = (REPO_ROOT / ".." / "encore").resolve()

FILE_HEADER = '''"""Generated protocol types from Encore OpenRPC document (doc-33 part 8).

DO NOT EDIT DIRECTLY. Generated with scripts/gen_protocol.py.
"""'''


def fetch_from_encore(encore_dir: Path, ref: str) -> tuple[dict[str, Any], str]:
    """Fetch OpenRPC document and commit hash from Encore git repository."""
    if not encore_dir.is_dir():
        raise RuntimeError(f"Encore repository not found at {encore_dir}")

    commit = subprocess.check_output(
        ["git", "-C", str(encore_dir), "rev-parse", ref],
        text=True,
    ).strip()

    raw = subprocess.check_output(
        ["git", "-C", str(encore_dir), "show", f"{ref}:sdk/plugin-protocol.openrpc.json"],
        text=True,
    )

    data = json.loads(raw)
    ordered_data: dict[str, Any] = {"x-encore-commit": commit}
    ordered_data.update(data)
    return ordered_data, commit


def generate_protocol_code(openrpc_data: dict[str, Any]) -> str:
    """Generate Python TypedDict code from OpenRPC components.schemas."""
    components = openrpc_data.get("components", {})
    if "schemas" not in components:
        raise ValueError("OpenRPC document missing components.schemas")

    openapi_doc = {
        "openapi": "3.0.0",
        "info": openrpc_data.get("info", {"title": "Encore Plugin Protocol", "version": "1"}),
        "components": components,
    }

    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", category=UserWarning, module="datamodel_code_generator")
        code = generate(
            json.dumps(openapi_doc),
            input_file_type=InputFileType.OpenAPI,
            output_model_type=DataModelType.TypingTypedDict,
            target_python_version=PythonVersion.PY_312,
            custom_file_header=FILE_HEADER,
            disable_timestamp=True,
            formatters=[Formatter.RUFF_CHECK, Formatter.RUFF_FORMAT],
        )

    if not isinstance(code, str):
        raise TypeError(f"Expected str from generate, got {type(code)}")

    if not code.endswith("\n"):
        code += "\n"

    return code


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Generate protocol types from Encore OpenRPC document."
    )
    parser.add_argument(
        "--encore-ref",
        nargs="?",
        const="run/bd-p3.12",
        default=None,
        help="Git ref in ../encore to copy the OpenRPC document from (default: run/bd-p3.12)",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Check that protocol.py matches without writing",
    )
    args = parser.parse_args()

    if args.encore_ref is not None:
        print(f"Fetching OpenRPC document from ../encore at ref {args.encore_ref}...")
        openrpc_data, commit = fetch_from_encore(ENCORE_DIR, args.encore_ref)
        PROTOCOL_DIR.mkdir(parents=True, exist_ok=True)
        with open(OPENRPC_PATH, "w", encoding="utf-8") as f:
            json.dump(openrpc_data, f, indent=2, ensure_ascii=False)
            f.write("\n")
        print(f"Wrote {OPENRPC_PATH} (commit {commit})")
    else:
        if not OPENRPC_PATH.is_file():
            print(
                f"Error: {OPENRPC_PATH} does not exist. Run with --encore-ref to fetch it.",
                file=sys.stderr,
            )
            return 1
        with open(OPENRPC_PATH, encoding="utf-8") as f:
            openrpc_data = json.load(f)

    generated_code = generate_protocol_code(openrpc_data)

    if args.check:
        if not PROTOCOL_PY_PATH.is_file():
            print(f"Error: {PROTOCOL_PY_PATH} does not exist.", file=sys.stderr)
            return 1
        current_code = PROTOCOL_PY_PATH.read_text(encoding="utf-8")
        if current_code != generated_code:
            print(f"Error: {PROTOCOL_PY_PATH} is out of date.", file=sys.stderr)
            return 1
        print(f"{PROTOCOL_PY_PATH} is up-to-date.")
        return 0

    PROTOCOL_PY_PATH.parent.mkdir(parents=True, exist_ok=True)
    PROTOCOL_PY_PATH.write_text(generated_code, encoding="utf-8")
    print(f"Wrote {PROTOCOL_PY_PATH}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
