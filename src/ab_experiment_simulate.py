#!/usr/bin/env python3
"""Generate user-level synthetic data for a six-arm e-commerce ad experiment.

Experiment layout
-----------------
group_id 0: control, no ad
group_id 1: 首页 Banner
group_id 2: Push 通知
group_id 3: 搜索结果
group_id 4: 好友分享
group_id 5: 积分商城

Each arm contains exactly 35,316 independently randomized users over 14 days.
The output deliberately has only these six columns and can be written to
CSV or Excel (XLSX):
    user_id, group_id, timestamp, channel, is_converted, payment_amount

This is synthetic data for validating the A/B analysis workflow, not evidence
of real business effects.
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd


DEFAULT_SEED = 20261101
DEFAULT_START_DATE = "2026-11-01"
N_PER_GROUP = 35_316
N_DAYS = 14
OUTPUT_COLUMNS = [
    "user_id",
    "group_id",
    "timestamp",
    "channel",
    "is_converted",
    "payment_amount",
]


@dataclass(frozen=True)
class Arm:
    group_id: int
    channel: str
    is_control: bool
    true_conversion_rate: float
    mean_payment_if_converted: float


# All treatment channels share the original design target:
# 12.5% -> 14.0% CVR, absolute +1.5 percentage points (relative +12%).
# With the same order-frequency structure, treatment AOV = 100 * 1.08 / 1.12
# gives an expected total-GMV lift of +8% versus control.
CONTROL_CVR = 0.125
TREATMENT_CVR = 0.140
CONTROL_MEAN_PAYMENT = 100.0
TREATMENT_MEAN_PAYMENT = CONTROL_MEAN_PAYMENT * 1.08 / (TREATMENT_CVR / CONTROL_CVR)

ARMS: tuple[Arm, ...] = (
    Arm(0, "无广告", True, CONTROL_CVR, CONTROL_MEAN_PAYMENT),
    Arm(1, "首页 Banner", False, TREATMENT_CVR, TREATMENT_MEAN_PAYMENT),
    Arm(2, "Push 通知", False, TREATMENT_CVR, TREATMENT_MEAN_PAYMENT),
    Arm(3, "搜索结果", False, TREATMENT_CVR, TREATMENT_MEAN_PAYMENT),
    Arm(4, "好友分享", False, TREATMENT_CVR, TREATMENT_MEAN_PAYMENT),
    Arm(5, "积分商城", False, TREATMENT_CVR, TREATMENT_MEAN_PAYMENT),
)


def _daily_counts(n_users: int = N_PER_GROUP, n_days: int = N_DAYS) -> list[int]:
    """Split one arm's users as evenly as possible across the fixed 14 days."""
    base, remainder = divmod(n_users, n_days)
    return [base + (1 if day < remainder else 0) for day in range(n_days)]


def _assignment_timestamps(
    rng: np.random.Generator, start_date: str
) -> pd.DatetimeIndex:
    start = date.fromisoformat(start_date)
    chunks: list[pd.DatetimeIndex] = []
    for day_index, count in enumerate(_daily_counts()):
        seconds = rng.integers(0, 86_400, size=count)
        day_start = pd.Timestamp(start + timedelta(days=day_index))
        chunks.append(day_start + pd.to_timedelta(seconds, unit="s"))
    return chunks[0].append(chunks[1:])


def generate_data(
    seed: int = DEFAULT_SEED, start_date: str = DEFAULT_START_DATE
) -> pd.DataFrame:
    """Return one row per randomized user with exactly the six agreed fields."""
    rng = np.random.default_rng(seed)
    frames: list[pd.DataFrame] = []

    for arm in ARMS:
        timestamps = _assignment_timestamps(rng, start_date)
        is_converted = rng.binomial(
            1, arm.true_conversion_rate, size=N_PER_GROUP
        ).astype(np.int8)

        # Only converted users have a positive payment amount.
        # Gamma(shape=4) keeps amounts positive and right-skewed.
        payment_amount = np.zeros(N_PER_GROUP, dtype=float)
        converted_mask = is_converted == 1
        payment_amount[converted_mask] = rng.gamma(
            shape=4.0,
            scale=arm.mean_payment_if_converted / 4.0,
            size=int(converted_mask.sum()),
        )
        payment_amount = np.round(payment_amount, 2)

        frames.append(
            pd.DataFrame(
                {
                    "user_id": np.full(N_PER_GROUP, "", dtype=object),
                    "group_id": np.full(N_PER_GROUP, arm.group_id, dtype=np.int8),
                    "timestamp": timestamps,
                    "channel": arm.channel,
                    "is_converted": is_converted,
                    "payment_amount": payment_amount,
                }
            )
        )

    users = pd.concat(frames, ignore_index=True)
    shuffle_order = rng.permutation(len(users))
    users = users.iloc[shuffle_order].reset_index(drop=True)
    users["user_id"] = [f"U{i:07d}" for i in range(1, len(users) + 1)]
    users = users[OUTPUT_COLUMNS]
    validate_data(users, start_date=start_date)
    return users


def validate_data(users: pd.DataFrame, start_date: str = DEFAULT_START_DATE) -> None:
    """Fail fast if generated data violate the experiment data contract."""
    if list(users.columns) != OUTPUT_COLUMNS:
        raise ValueError(f"Unexpected columns: {list(users.columns)}")
    if len(users) != N_PER_GROUP * len(ARMS):
        raise ValueError("Unexpected total row count")
    if users["user_id"].duplicated().any():
        raise ValueError("user_id must identify one randomization unit")
    if users[OUTPUT_COLUMNS].isna().any().any():
        raise ValueError("Required fields contain missing values")

    counts = users.groupby("group_id", sort=True).size().to_dict()
    if counts != {arm.group_id: N_PER_GROUP for arm in ARMS}:
        raise ValueError(f"Each arm must have {N_PER_GROUP} users: {counts}")

    expected_channels = {arm.group_id: arm.channel for arm in ARMS}
    observed_channels = users.groupby("group_id")["channel"].unique().to_dict()
    for group_id, labels in observed_channels.items():
        if len(labels) != 1 or labels[0] != expected_channels[int(group_id)]:
            raise ValueError(f"Unexpected channel label for group {group_id}: {labels}")

    converted = pd.to_numeric(users["is_converted"], errors="coerce")
    payment = pd.to_numeric(users["payment_amount"], errors="coerce")
    if converted.isna().any() or not converted.isin([0, 1]).all():
        raise ValueError("is_converted must contain only 0/1")
    if payment.isna().any() or not np.isfinite(payment).all() or (payment < 0).any():
        raise ValueError("payment_amount must be finite and non-negative")
    if (payment[converted == 0] != 0).any():
        raise ValueError("Non-converted users must have payment_amount=0")
    if (payment[converted == 1] <= 0).any():
        raise ValueError("Converted users must have payment_amount>0")

    parsed_time = pd.to_datetime(users["timestamp"], errors="coerce")
    if parsed_time.isna().any():
        raise ValueError("timestamp contains unparseable values")
    start = pd.Timestamp(start_date)
    if parsed_time.min() < start or parsed_time.max() >= start + pd.Timedelta(days=N_DAYS):
        raise ValueError("timestamp falls outside the 14-day assignment period")


def write_table(users: pd.DataFrame, output: Path) -> None:
    """Write CSV or XLSX based on the output suffix."""
    output = output.expanduser().resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    suffix = output.suffix.lower()
    if suffix == ".csv":
        users.to_csv(output, index=False, encoding="utf-8-sig")
    elif suffix == ".xlsx":
        users.to_excel(output, index=False, engine="openpyxl")
    else:
        raise ValueError("Output must end with .csv or .xlsx")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("data/ab_experiment_users.xlsx"),
        help="Destination .csv or .xlsx path (default: data/ab_experiment_users.xlsx).",
    )
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--start-date", default=DEFAULT_START_DATE)
    return parser.parse_args()


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    args = parse_args()
    users = generate_data(seed=args.seed, start_date=args.start_date)
    write_table(users, args.output)

    summary = (
        users.groupby(["group_id", "channel"], as_index=False)
        .agg(
            users=("user_id", "nunique"),
            conversions=("is_converted", "sum"),
            cvr=("is_converted", "mean"),
            total_gmv=("payment_amount", "sum"),
        )
        .sort_values("group_id")
    )
    print(f"Wrote {len(users):,} user rows to {args.output.expanduser().resolve()}")
    print(summary.to_string(index=False, formatters={"cvr": "{:.4%}".format, "total_gmv": "{:,.2f}".format}))


if __name__ == "__main__":
    main()
