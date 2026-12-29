#!/usr/bin/env python3
"""Entry point for the agent-link skill."""

from __future__ import annotations

import sys
from pathlib import Path

if sys.version_info < (3, 10):
    sys.exit(
        "ACH-agent-link requires Python 3.10+ (found "
        f"{sys.version_info.major}.{sys.version_info.minor}). "
        "On macOS install a newer interpreter with `brew install python@3.12` or "
        "`uv python install 3.12`, then rerun with `python3.12`."
    )

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agentlink.cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
