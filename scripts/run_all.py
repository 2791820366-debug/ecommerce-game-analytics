#!/usr/bin/env python3
"""Convenience wrapper around workflow/run_workflow.py."""

from __future__ import annotations

import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from workflow.run_workflow import run_pipeline  # noqa: E402


if __name__ == "__main__":
    run_pipeline()
