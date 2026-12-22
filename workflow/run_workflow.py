#!/usr/bin/env python3
"""Run the already-confirmed ab-experiment and funnel-analysis skill plans.

This runner intentionally does not create the previous custom Markdown reports
or BI helper workbook. It executes the two formal skill pipelines and writes
their reports, evidence, validation files, and manifests inside this repository:

    reports/ab-experiment/ecommerce-game-20261221/
    reports/funnel-analysis/ecommerce-game-20261221/

The existing input workbooks and confirmed plans are hash-bound, so this script
does not regenerate or modify them.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
AB_SKILL = ROOT / "workflow" / "skills" / "ab-experiment"
FUNNEL_SKILL = ROOT / "workflow" / "skills" / "funnel-analysis"
AB_RUN = ROOT / "reports" / "ab-experiment" / "ecommerce-game-20261221"
FUNNEL_RUN = ROOT / "reports" / "funnel-analysis" / "ecommerce-game-20261221"

AB_INPUT = ROOT / "data" / "ab_experiment_users.xlsx"
FUNNEL_INPUT = ROOT / "data" / "funnel_events.xlsx"


def _run(command: list[str], cwd: Path) -> None:
    print("\n$", " ".join(f'"{part}"' if " " in part else part for part in command), flush=True)
    subprocess.run(command, cwd=cwd, check=True)


def run_pipeline() -> None:
    """Execute both formal skill pipelines against their confirmed plans."""
    python = sys.executable
    _run(
        [
            python,
            "-B",
            "scripts/run_ab_end_of_study.py",
            "run",
            "--input",
            str(AB_INPUT),
            "--project",
            "references/projects/ecommerce-game-ad-ab.yaml",
            "--plan",
            str(AB_RUN / "plan.yaml"),
            "--out",
            str(AB_RUN),
        ],
        cwd=AB_SKILL,
    )
    _run(
        [
            python,
            "-B",
            "scripts/run_funnel.py",
            "run",
            "--input",
            str(FUNNEL_INPUT),
            "--projects-dir",
            "references/projects",
            "--plan",
            str(FUNNEL_RUN / "plan.yaml"),
            "--out-dir",
            str(FUNNEL_RUN),
        ],
        cwd=FUNNEL_SKILL,
    )
    print("\nReports:")
    print(" -", AB_RUN / "report.html")
    print(" -", FUNNEL_RUN / "report.html")


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    run_pipeline()
