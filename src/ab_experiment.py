#!/usr/bin/env python3
"""End-of-study analysis for the six-arm e-commerce ad experiment.

Included:
  1. Sample Ratio Mismatch (SRM): chi-square goodness-of-fit across six arms.
  2. Primary metric CVR: each treatment channel vs the common control using a
     pooled two-proportion z test, with Holm adjustment across five channels.
  3. Auxiliary metric total GMV: each treatment channel vs control using a
     Welch test on user-level payment amounts (zeros retained), with a separate
     Holm adjustment across five channels.

The default alternative is one-sided "greater" to match the stated hypothesis
H1: treatment > control. Use --alternative two-sided for two-sided p-values.
The code prints results and does not create report or data files.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from scipy.stats import chi2, norm
from scipy.stats import t as student_t

from ab_experiment_simulate import (
    ARMS,
    DEFAULT_SEED,
    DEFAULT_START_DATE,
    N_PER_GROUP,
    OUTPUT_COLUMNS,
    generate_data,
)


CONTROL_ID = 0
TREATMENT_IDS = tuple(arm.group_id for arm in ARMS if not arm.is_control)
EXPECTED_CHANNELS = {arm.group_id: arm.channel for arm in ARMS}
Z_975 = 1.959963984540054


def wilson_interval(x: int, n: int, z: float = Z_975) -> tuple[float, float]:
    """Wilson score 95% interval for one binomial proportion."""
    p = x / n
    z2 = z * z
    denominator = 1.0 + z2 / n
    center = (p + z2 / (2.0 * n)) / denominator
    half = z * math.sqrt(p * (1.0 - p) / n + z2 / (4.0 * n * n)) / denominator
    return max(0.0, center - half), min(1.0, center + half)


def newcombe_wilson_difference_ci(
    x_control: int, n_control: int, x_treatment: int, n_treatment: int
) -> tuple[float, float]:
    """Newcombe-Wilson 95% CI for p_treatment - p_control."""
    l_c, u_c = wilson_interval(x_control, n_control)
    l_t, u_t = wilson_interval(x_treatment, n_treatment)
    p_c = x_control / n_control
    p_t = x_treatment / n_treatment
    difference = p_t - p_c
    lower = difference - math.sqrt((p_t - l_t) ** 2 + (u_c - p_c) ** 2)
    upper = difference + math.sqrt((u_t - p_t) ** 2 + (p_c - l_c) ** 2)
    return lower, upper


def holm_adjust(p_values: dict[int, float]) -> dict[int, float]:
    """Holm step-down adjusted p-values, preserving the input keys."""
    m = len(p_values)
    ordered = sorted(p_values.items(), key=lambda item: item[1])
    adjusted: dict[int, float] = {}
    running_max = 0.0
    for rank, (key, p_value) in enumerate(ordered):
        candidate = min(1.0, (m - rank) * p_value)
        running_max = max(running_max, candidate)
        adjusted[key] = running_max
    return adjusted


def validate_input(users: pd.DataFrame) -> pd.DataFrame:
    """Validate the user-level contract and return a normalized copy."""
    if list(users.columns) != OUTPUT_COLUMNS:
        raise ValueError(
            f"Expected columns {OUTPUT_COLUMNS}, received {list(users.columns)}"
        )
    if users.empty:
        raise ValueError("Input data is empty")
    if users[OUTPUT_COLUMNS].isna().any().any():
        raise ValueError("Required columns contain missing values")

    data = users.copy()
    if data["user_id"].duplicated().any():
        raise ValueError("user_id must be unique: one row per randomized user")

    data["group_id"] = pd.to_numeric(data["group_id"], errors="coerce")
    if data["group_id"].isna().any() or not np.equal(
        data["group_id"], data["group_id"].round()
    ).all():
        raise ValueError("group_id must be integer-like")
    data["group_id"] = data["group_id"].astype(int)
    if set(data["group_id"]) != set(EXPECTED_CHANNELS):
        raise ValueError(
            f"Expected group_id values {sorted(EXPECTED_CHANNELS)}, "
            f"received {sorted(data['group_id'].unique())}"
        )

    observed_channels = data.groupby("group_id")["channel"].unique().to_dict()
    for group_id, labels in observed_channels.items():
        if len(labels) != 1 or labels[0] != EXPECTED_CHANNELS[int(group_id)]:
            raise ValueError(
                f"group_id {group_id} must map to exactly one channel "
                f"'{EXPECTED_CHANNELS[int(group_id)]}', received {list(labels)}"
            )

    data["is_converted"] = pd.to_numeric(data["is_converted"], errors="coerce")
    if data["is_converted"].isna().any() or not data["is_converted"].isin([0, 1]).all():
        raise ValueError("is_converted must contain only 0 and 1")
    data["is_converted"] = data["is_converted"].astype(int)

    data["payment_amount"] = pd.to_numeric(data["payment_amount"], errors="coerce")
    if (
        data["payment_amount"].isna().any()
        or not np.isfinite(data["payment_amount"]).all()
        or (data["payment_amount"] < 0).any()
    ):
        raise ValueError("payment_amount must be finite and non-negative")
    if (data.loc[data["is_converted"] == 0, "payment_amount"] != 0).any():
        raise ValueError("Non-converted users must have payment_amount=0")
    if (data.loc[data["is_converted"] == 1, "payment_amount"] <= 0).any():
        raise ValueError("Converted users must have positive payment_amount")

    data["timestamp"] = pd.to_datetime(data["timestamp"], errors="coerce")
    if data["timestamp"].isna().any():
        raise ValueError("timestamp contains unparseable values")
    return data


def srm_check(data: pd.DataFrame) -> dict[str, Any]:
    """Equal-allocation chi-square goodness-of-fit SRM across all six arms."""
    counts = (
        data.groupby(["group_id", "channel"], sort=True)
        .agg(users=("user_id", "nunique"))
        .reset_index()
    )
    total = int(counts["users"].sum())
    n_arms = len(counts)
    expected = total / n_arms
    statistic = float((((counts["users"] - expected) ** 2) / expected).sum())
    degrees_freedom = n_arms - 1
    p_value = float(chi2.sf(statistic, degrees_freedom))

    if p_value >= 0.01:
        status = "pass"
    elif p_value >= 0.001:
        status = "warning"
    else:
        status = "severe_mismatch"

    arms = []
    for row in counts.itertuples(index=False):
        arms.append(
            {
                "group_id": int(row.group_id),
                "channel": row.channel,
                "users": int(row.users),
                "expected": expected,
            }
        )
    return {
        "test": "chi-square goodness-of-fit; equal allocation across six arms",
        "hypothesis": "Observed arm counts follow the planned equal allocation",
        "total_users": total,
        "expected_per_arm": expected,
        "chi2": statistic,
        "df": degrees_freedom,
        "p_value": p_value,
        "status": status,
        "arms": arms,
    }


def cvr_comparisons(
    data: pd.DataFrame, alpha: float, alternative: str
) -> dict[str, Any]:
    """Treatment-vs-control CVR tests with Holm adjustment within CVR."""
    control = data.loc[data["group_id"] == CONTROL_ID]
    n_c = len(control)
    x_c = int(control["is_converted"].sum())
    p_c = x_c / n_c

    rows: list[dict[str, Any]] = []
    raw_p: dict[int, float] = {}
    for group_id in TREATMENT_IDS:
        treatment = data.loc[data["group_id"] == group_id]
        n_t = len(treatment)
        x_t = int(treatment["is_converted"].sum())
        p_t = x_t / n_t
        difference = p_t - p_c
        pooled = (x_c + x_t) / (n_c + n_t)
        se = math.sqrt(pooled * (1.0 - pooled) * (1.0 / n_c + 1.0 / n_t))
        z_stat = difference / se
        p_raw = (
            float(norm.sf(z_stat))
            if alternative == "greater"
            else float(2.0 * norm.sf(abs(z_stat)))
        )
        ci_low, ci_high = newcombe_wilson_difference_ci(x_c, n_c, x_t, n_t)

        relative_lift = p_t / p_c - 1.0
        se_log_rr = math.sqrt(
            (1.0 - p_t) / (n_t * p_t) + (1.0 - p_c) / (n_c * p_c)
        )
        rel_low = math.exp(math.log(p_t / p_c) - Z_975 * se_log_rr) - 1.0
        rel_high = math.exp(math.log(p_t / p_c) + Z_975 * se_log_rr) - 1.0

        row = {
            "evidence_id": f"CVR-H{group_id:02d}",
            "group_id": group_id,
            "channel": EXPECTED_CHANNELS[group_id],
            "control_n": n_c,
            "treatment_n": n_t,
            "control_conversions": x_c,
            "treatment_conversions": x_t,
            "control_rate": p_c,
            "treatment_rate": p_t,
            "absolute_lift": difference,
            "relative_lift": relative_lift,
            "difference_ci95_newcombe_wilson": [ci_low, ci_high],
            "relative_lift_ci95_log": [rel_low, rel_high],
            "test": "pooled two-proportion z",
            "alternative": alternative,
            "z": z_stat,
            "p_raw": p_raw,
        }
        rows.append(row)
        raw_p[group_id] = p_raw

    adjusted = holm_adjust(raw_p)
    for row in rows:
        row["p_holm"] = adjusted[row["group_id"]]
        row["raw_significant"] = bool(row["p_raw"] < alpha)
        row["holm_significant"] = bool(row["p_holm"] < alpha)
        row["direction"] = (
            "beneficial" if row["absolute_lift"] > 0 else "unfavorable"
        )
        row["favorable_after_holm"] = bool(
            row["holm_significant"] and row["absolute_lift"] > 0
        )

    return {
        "metric": "下单转化率 CVR = 24小时内至少一次下单的随机用户占比",
        "denominator": "全部随机分配用户；未下单者保留为 0",
        "family_size": len(TREATMENT_IDS),
        "multiplicity_method": "Holm step-down, separately within the CVR family",
        "alpha": alpha,
        "alternative": alternative,
        "comparisons": rows,
    }


def total_gmv_comparisons(
    data: pd.DataFrame, alpha: float, alternative: str
) -> dict[str, Any]:
    """Treatment-vs-control total-GMV tests with Holm within the GMV family.

    Group totals are sums over all randomized users. The Welch contrast is
    formed on those total sums: Var(sum_t) = n_t * s_t^2. When arms are equally
    sized, this is algebraically identical to Welch on per-user payment_amount.
    """
    control_payment = data.loc[
        data["group_id"] == CONTROL_ID, "payment_amount"
    ].to_numpy(dtype=float)
    n_c = len(control_payment)
    sum_c = float(control_payment.sum())
    var_c = float(control_payment.var(ddof=1))
    if sum_c <= 0:
        raise ValueError("Control total GMV must be positive")

    rows: list[dict[str, Any]] = []
    raw_p: dict[int, float] = {}
    for group_id in TREATMENT_IDS:
        treatment_payment = data.loc[
            data["group_id"] == group_id, "payment_amount"
        ].to_numpy(dtype=float)
        n_t = len(treatment_payment)
        sum_t = float(treatment_payment.sum())
        var_t = float(treatment_payment.var(ddof=1))

        total_difference = sum_t - sum_c
        # Independent-group variance of the two total sums.
        variance_component_t = n_t * var_t
        variance_component_c = n_c * var_c
        se_total = math.sqrt(variance_component_t + variance_component_c)
        if se_total == 0:
            raise ValueError("Cannot compute Welch test with zero variance")
        t_stat = total_difference / se_total
        df = (variance_component_t + variance_component_c) ** 2 / (
            variance_component_t**2 / (n_t - 1)
            + variance_component_c**2 / (n_c - 1)
        )
        p_raw = (
            float(student_t.sf(t_stat, df))
            if alternative == "greater"
            else float(2.0 * student_t.sf(abs(t_stat), df))
        )
        critical = float(student_t.ppf(0.975, df))
        ci_low = total_difference - critical * se_total
        ci_high = total_difference + critical * se_total

        row = {
            "evidence_id": f"GMV-H{group_id:02d}",
            "group_id": group_id,
            "channel": EXPECTED_CHANNELS[group_id],
            "control_n": n_c,
            "treatment_n": n_t,
            "control_total_gmv": sum_c,
            "treatment_total_gmv": sum_t,
            "total_gmv_lift": total_difference,
            "relative_lift": sum_t / sum_c - 1.0,
            "difference_ci95_welch": [ci_low, ci_high],
            "test": "Welch t on total GMV over all randomized users",
            "alternative": alternative,
            "t": t_stat,
            "df": df,
            "p_raw": p_raw,
        }
        rows.append(row)
        raw_p[group_id] = p_raw

    adjusted = holm_adjust(raw_p)
    for row in rows:
        row["p_holm"] = adjusted[row["group_id"]]
        row["raw_significant"] = bool(row["p_raw"] < alpha)
        row["holm_significant"] = bool(row["p_holm"] < alpha)
        row["direction"] = (
            "beneficial" if row["total_gmv_lift"] > 0 else "unfavorable"
        )
        row["favorable_after_holm"] = bool(
            row["holm_significant"] and row["total_gmv_lift"] > 0
        )

    return {
        "metric": "总 GMV = 全部分配用户 payment_amount 之和（未转化用户保留 0）",
        "family_size": len(TREATMENT_IDS),
        "multiplicity_method": "Holm step-down, separately within the GMV family",
        "alpha": alpha,
        "alternative": alternative,
        "comparisons": rows,
    }


def analyze(
    users: pd.DataFrame, alpha: float = 0.05, alternative: str = "greater"
) -> dict[str, Any]:
    """Run SRM, CVR end-of-study tests, GMV tests, and Holm corrections."""
    if not 0.0 < alpha < 1.0:
        raise ValueError("alpha must be between 0 and 1")
    if alternative not in {"greater", "two-sided"}:
        raise ValueError("alternative must be 'greater' or 'two-sided'")
    data = validate_input(users)
    return {
        "design": {
            "arms": len(ARMS),
            "planned_users_per_arm": N_PER_GROUP,
            "control_group_id": CONTROL_ID,
            "treatment_group_ids": list(TREATMENT_IDS),
            "primary_metric": "CVR",
            "auxiliary_metric": "total GMV",
            "multiplicity": "Holm correction across five treatment-vs-control comparisons per metric",
        },
        "srm": srm_check(data),
        "cvr": cvr_comparisons(data, alpha, alternative),
        "total_gmv": total_gmv_comparisons(data, alpha, alternative),
    }


def _p(value: float) -> str:
    return f"{value:.3e}"


def print_report(result: dict[str, Any]) -> None:
    """Print a compact end-of-study report to the terminal."""
    srm = result["srm"]
    print("\n=== 1. 样本比例检查 SRM ===")
    print(f"检验: {srm['test']}; chi2={srm['chi2']:.4f}, df={srm['df']}, p={srm['p_value']:.4f}, status={srm['status']}")
    for arm in srm["arms"]:
        print(f"  group_id={arm['group_id']} | {arm['channel']:<12} | n={arm['users']:,} | expected={arm['expected']:,.1f}")

    cvr = result["cvr"]
    print("\n=== 2. 主指标：下单转化率 CVR（对照 vs 各实验渠道）===")
    print(f"检验: {cvr['comparisons'][0]['test']} ({cvr['alternative']}); Holm 校正族大小={cvr['family_size']}")
    print("id   channel         control    treatment   abs_lift   rel_lift   z        p_raw      p_holm     Holm显著")
    for row in cvr["comparisons"]:
        print(
            f"{row['group_id']:<4} {row['channel']:<12} "
            f"{row['control_rate']:>9.4%} {row['treatment_rate']:>10.4%} "
            f"{row['absolute_lift']:>+9.4%} {row['relative_lift']:>+9.4%} "
            f"{row['z']:>8.3f} {_p(row['p_raw']):>10} {_p(row['p_holm']):>10} "
            f"{'YES' if row['favorable_after_holm'] else 'NO'}"
        )
        lo, hi = row["difference_ci95_newcombe_wilson"]
        print(f"     effect 95% CI (Newcombe-Wilson): [{lo:+.4%}, {hi:+.4%}], raw significant={row['raw_significant']}")

    gmv = result["total_gmv"]
    print("\n=== 3. 辅助指标：总 GMV（对照 vs 各实验渠道）===")
    print(f"检验: {gmv['comparisons'][0]['test']} ({gmv['alternative']}); Holm 校正族大小={gmv['family_size']}")
    print("id   channel         control GMV    treatment GMV  lift       rel_lift   t        df        p_raw      p_holm     Holm显著")
    for row in gmv["comparisons"]:
        print(
            f"{row['group_id']:<4} {row['channel']:<12} "
            f"{row['control_total_gmv']:>13,.2f} {row['treatment_total_gmv']:>14,.2f} "
            f"{row['total_gmv_lift']:>+10,.2f} {row['relative_lift']:>+9.4%} "
            f"{row['t']:>8.3f} {row['df']:>9.1f} {_p(row['p_raw']):>10} {_p(row['p_holm']):>10} "
            f"{'YES' if row['favorable_after_holm'] else 'NO'}"
        )
        lo, hi = row["difference_ci95_welch"]
        print(f"     total-GMV difference 95% CI (Welch): [{lo:+,.2f}, {hi:+,.2f}], raw significant={row['raw_significant']}")
    print("\n注：CVR 与 GMV 各自在指标内做 5 次比较的 Holm 校正；全为仿真结果，不代表真实业务效果。")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--input",
        type=str,
        default=None,
        help="User-level CSV/XLSX. If omitted, data are generated in memory by ab_experiment_simulate.py.",
    )
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--start-date", default=DEFAULT_START_DATE)
    parser.add_argument("--alpha", type=float, default=0.05)
    parser.add_argument(
        "--alternative",
        choices=["greater", "two-sided"],
        default="greater",
        help="One-sided greater matches H1: treatment > control.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print all results as JSON instead of terminal tables.",
    )
    return parser.parse_args()


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    args = parse_args()
    if args.input:
        suffix = Path(args.input).suffix.lower()
        if suffix == ".csv":
            users = pd.read_csv(args.input)
        elif suffix == ".xlsx":
            users = pd.read_excel(args.input, engine="openpyxl")
        else:
            raise ValueError("--input must end with .csv or .xlsx")
    else:
        users = generate_data(seed=args.seed, start_date=args.start_date)
    result = analyze(users, alpha=args.alpha, alternative=args.alternative)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
    else:
        print_report(result)


if __name__ == "__main__":
    main()
