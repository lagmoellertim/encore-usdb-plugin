#!/usr/bin/env python3
"""Verifies everything, the way the run's last step and the main agent (when told) do:

    python3 scripts/verify.py

uv sync --frozen, ruff, pyright, pytest. Before the skeleton ticket has created pyproject.toml there is
nothing to check, and it says so. Standard library only.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

STEPS = [
    ["uv", "sync", "--frozen"],
    ["uv", "run", "ruff", "check"],
    ["uv", "run", "pyright"],
    ["uv", "run", "pytest", "-q"],
]


def main() -> int:
    if not Path("pyproject.toml").is_file():
        print("No pyproject.toml yet: nothing to verify.")
        return 0
    for i, step in enumerate(STEPS, 1):
        print(f"===> [{i}/{len(STEPS)}] {' '.join(step)}")
        if subprocess.run(step).returncode != 0:
            print(f"\nverify.py failed at: {' '.join(step)}", file=sys.stderr)
            return 1
    print("\n===> verify.py passes.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
