"""Vercel Python Fluid Compute entrypoint for Policy Copilot Platform FastAPI backend."""

from __future__ import annotations

import sys
from pathlib import Path

_SRC = str(Path(__file__).resolve().parent / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

from aiplatform.bootstrap import build_app  # noqa: E402

app = build_app()
