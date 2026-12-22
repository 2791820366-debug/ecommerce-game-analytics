#!/usr/bin/env python3
"""Strict-order funnel analysis for the e-commerce egg-game event data.

Implements the core conventions used by the local funnel-analysis skill:
  * event-detail input only, one row per event;
  * each user enters once at the first impression and must be mature within
    the fixed 7-day conversion window;
  * later stages must occur strictly after the previous matched stage and no
    later than the user's deadline;
  * cumulative arrival, adjacent conditional conversion, conditional drop-off,
    absolute drop-off, Wilson 95% intervals, channel breakdown and matched GMV;
  * two separate diagnostics: weakest conditional conversion and largest
    absolute drop-off.
"""

from __future__ import annotations

import argparse
import bisect
import json
import math
import sys
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from scipy.stats import norm

from funnel_analysis_simulate import (
    ALL_BEHAVIOR_TYPES,
    CONVERSION_WINDOW_DAYS,
    FUNNEL_COLUMNS,
    FUNNEL_STAGES,
    REWARD_TYPES,
    STAGE_INDEX,
)


DEFAULT_OBSERVATION_END = "2026-11-22 00:00:00"
Z_975 = 1.959963984540054


def wilson_interval(x: int, n: int) -> tuple[float | None, float | None]:
    """Wilson score interval; returns (None, None) when denominator is zero."""
    if n <= 0:
        return None, None
    p = x / n
    z2 = Z_975 * Z_975
    denominator = 1.0 + z2 / n
    center = (p + z2 / (2.0 * n)) / denominator
    half = (
        Z_975
        * math.sqrt(p * (1.0 - p) / n + z2 / (4.0 * n * n))
        / denominator
    )
    return max(0.0, center - half), min(1.0, center + half)


def read_events(path: str | Path) -> pd.DataFrame:
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix == ".csv":
        return pd.read_csv(path)
    if suffix == ".xlsx":
        return pd.read_excel(path, engine="openpyxl")
    raise ValueError("Input must be a .csv or .xlsx file")


def validate_events(events: pd.DataFrame) -> pd.DataFrame:
    """Validate the event-detail contract without assuming generated order."""
    if list(events.columns) != FUNNEL_COLUMNS:
        raise ValueError(
            f"Expected columns {FUNNEL_COLUMNS}, received {list(events.columns)}"
        )
    if events.empty:
        raise ValueError("Event table is empty")
    required = ["user_id", "timestamp", "behavior_type", "channel"]
    if events[required].isna().any().any():
        raise ValueError("Required event fields contain missing values")
    unknown = sorted(set(events["behavior_type"]) - set(ALL_BEHAVIOR_TYPES))
    if unknown:
        raise ValueError(f"Unknown behavior_type values: {unknown}")

    data = events.copy()
    data["timestamp"] = pd.to_datetime(data["timestamp"], errors="coerce")
    if data["timestamp"].isna().any():
        raise ValueError("timestamp contains unparseable values")
    if (data.groupby("user_id")["channel"].nunique() > 1).any():
        raise ValueError("Each user must map to exactly one channel")

    data["payment_amount"] = pd.to_numeric(data["payment_amount"], errors="coerce")
    pay_mask = data["behavior_type"].eq("pay_success")
    if data.loc[~pay_mask, "payment_amount"].notna().any():
        raise ValueError("payment_amount may be populated only on pay_success")
    pay_values = data.loc[pay_mask, "payment_amount"]
    if pay_values.isna().any() or not np.isfinite(pay_values).all() or (pay_values <= 0).any():
        raise ValueError("Every pay_success event needs a finite positive payment_amount")

    lottery_mask = data["behavior_type"].eq("lottery_open")
    if data.loc[~lottery_mask, "reward_type"].notna().any():
        raise ValueError("reward_type may be populated only on lottery_open")
    lottery_rewards = data.loc[lottery_mask, "reward_type"]
    if lottery_rewards.isna().any() or not lottery_rewards.isin(REWARD_TYPES).all():
        raise ValueError(
            f"Every lottery_open event needs reward_type in {list(REWARD_TYPES)}"
        )
    return data


def _eligible_users(
    data: pd.DataFrame, observation_end: pd.Timestamp, window_days: int
) -> dict[str, Any]:
    """Match each mature user's strictly ordered prefix of funnel stages."""
    ns_per_day = 86_400_000_000_000
    rows: list[tuple[Any, ...]] = []
    no_entry = 0
    after_observation = 0
    immature = 0
    observation_end_ns = int(observation_end.value)

    # Retention events are not steps of the funnel and must not affect matching.
    funnel_data = data.loc[data["behavior_type"].isin(FUNNEL_STAGES)]
    ordered = funnel_data.sort_values(
        ["user_id", "timestamp"], kind="mergesort"
    ).reset_index(drop=True)
    user_codes, user_ids = pd.factorize(ordered["user_id"], sort=False)
    group_sizes = np.bincount(user_codes, minlength=len(user_ids))
    starts = np.concatenate(([0], np.cumsum(group_sizes)[:-1])).astype(int)

    stage_values = ordered["behavior_type"].map(STAGE_INDEX).to_numpy(dtype=int)
    time_values = ordered["timestamp"].to_numpy(dtype="datetime64[ns]").astype(np.int64)
    payment_values = ordered["payment_amount"].to_numpy(dtype=float)
    channels = ordered["channel"].astype(str).to_numpy()

    for code, user_id in enumerate(user_ids):
        start = int(starts[code])
        end = start + int(group_sizes[code])
        stage_times: list[list[int]] = [[] for _ in FUNNEL_STAGES]
        stage_payments: list[list[float]] = [[] for _ in FUNNEL_STAGES]
        for position in range(start, end):
            stage_index = int(stage_values[position])
            stage_times[stage_index].append(int(time_values[position]))
            stage_payments[stage_index].append(float(payment_values[position]))

        if not stage_times[0]:
            no_entry += 1
            continue

        first_time = stage_times[0][0]
        if first_time > observation_end_ns:
            after_observation += 1
            continue
        deadline_ns = first_time + int(window_days) * ns_per_day
        if deadline_ns > observation_end_ns:
            immature += 1
            continue

        current_time = first_time
        reached = 1
        completion_time: int | None = None
        matched_payment = 0.0
        for stage_index in range(1, len(FUNNEL_STAGES)):
            candidates = stage_times[stage_index]
            position = bisect.bisect_right(candidates, current_time)
            if position >= len(candidates) or candidates[position] > deadline_ns:
                break
            current_time = candidates[position]
            reached = stage_index + 1
            if stage_index == len(FUNNEL_STAGES) - 1:
                completion_time = current_time
                matched_payment = stage_payments[stage_index][position]

        rows.append(
            (
                user_id,
                channels[start],
                first_time,
                reached,
                completion_time,
                matched_payment,
            )
        )

    matched = pd.DataFrame(
        rows,
        columns=[
            "user_id",
            "channel",
            "first_impression_ns",
            "reached",
            "completion_time_ns",
            "payment_amount",
        ],
    )
    return {
        "matched": matched,
        "no_entry_users": int(no_entry),
        "after_observation_users": int(after_observation),
        "immature_excluded_users": int(immature),
    }


def _stage_summary(reached: np.ndarray, completions_ns: list[int], first_ns: list[int]) -> dict[str, Any]:
    entrants = int(len(reached))
    counts = [int((reached > stage).sum()) for stage in range(len(FUNNEL_STAGES))]

    stages: list[dict[str, Any]] = []
    for index, (name, count) in enumerate(zip(FUNNEL_STAGES, counts)):
        rate = count / entrants if entrants else None
        low, high = wilson_interval(count, entrants)
        stages.append(
            {
                "stage_index": index,
                "stage": name,
                "users": count,
                "cumulative_rate_vs_impression": rate,
                "cumulative_rate_ci95_wilson": [low, high] if low is not None else None,
            }
        )

    transitions: list[dict[str, Any]] = []
    for index in range(1, len(FUNNEL_STAGES)):
        previous_count, count = counts[index - 1], counts[index]
        conditional = count / previous_count if previous_count else None
        low, high = wilson_interval(count, previous_count)
        drop_count = previous_count - count
        transitions.append(
            {
                "transition_id": f"T{index:02d}",
                "from_stage": FUNNEL_STAGES[index - 1],
                "to_stage": FUNNEL_STAGES[index],
                "from_users": previous_count,
                "to_users": count,
                "conditional_conversion_rate": conditional,
                "conditional_conversion_ci95_wilson": [low, high] if low is not None else None,
                "dropoff_users": drop_count,
                "conditional_dropoff_rate": (drop_count / previous_count) if previous_count else None,
                "loss_share_of_all_impressions": (drop_count / entrants) if entrants else None,
            }
        )

    valid_transitions = [t for t in transitions if t["conditional_dropoff_rate"] is not None]
    weakest = (
        max(valid_transitions, key=lambda item: item["conditional_dropoff_rate"])
        if valid_transitions
        else None
    )
    largest = max(transitions, key=lambda item: item["dropoff_users"]) if transitions else None

    completion_lags_days = [
        (complete - first) / 86_400_000_000_000
        for complete, first in zip(completions_ns, first_ns)
        if complete is not None
    ]
    lag_summary = None
    if completion_lags_days:
        lag_summary = {
            "completed_users": len(completion_lags_days),
            "mean_days": float(np.mean(completion_lags_days)),
            "p50_days": float(np.percentile(completion_lags_days, 50)),
            "p90_days": float(np.percentile(completion_lags_days, 90)),
        }

    return {
        "entrants": entrants,
        "stage_counts": counts,
        "stages": stages,
        "transitions": transitions,
        "weakest_conditional_transition": weakest,
        "largest_absolute_dropoff_transition": largest,
        "completion_lag": lag_summary,
    }


def analyze_funnel(
    events: pd.DataFrame,
    observation_end: str = DEFAULT_OBSERVATION_END,
    window_days: int = CONVERSION_WINDOW_DAYS,
) -> dict[str, Any]:
    """Run strict-order funnel analysis overall and by channel."""
    data = validate_events(events)
    observation_end = pd.Timestamp(observation_end)
    if window_days <= 0:
        raise ValueError("window_days must be positive")
    eligibility = _eligible_users(data, observation_end, window_days)
    matched = eligibility["matched"]
    if matched.empty:
        raise ValueError("No mature users with a valid impression event")

    reached = matched["reached"].to_numpy(dtype=int)
    completions = matched["completion_time_ns"].tolist()
    firsts = matched["first_impression_ns"].tolist()
    overall = _stage_summary(reached, completions, firsts)

    # The last stage is always pay_success for this fixed path.
    overall["matched_gmv"] = float(matched["payment_amount"].sum())
    overall["matched_payers"] = int((reached == len(FUNNEL_STAGES)).sum())

    channels: list[dict[str, Any]] = []
    for channel, group in matched.groupby("channel", sort=False):
        channel_reached = group["reached"].to_numpy(dtype=int)
        summary = _stage_summary(
            channel_reached,
            group["completion_time_ns"].tolist(),
            group["first_impression_ns"].tolist(),
        )
        summary["channel"] = str(channel)
        summary["matched_gmv"] = float(group["payment_amount"].sum())
        summary["matched_payers"] = int(
            (channel_reached == len(FUNNEL_STAGES)).sum()
        )
        channels.append(summary)

    return {
        "path": FUNNEL_STAGES,
        "window_days": int(window_days),
        "observation_end": str(observation_end),
        "data_quality": {
            "rows": int(len(data)),
            "unique_users": int(data["user_id"].nunique()),
            "mature_impression_users": int(overall["entrants"]),
            "no_entry_users_excluded": eligibility["no_entry_users"],
            "after_observation_users_excluded": eligibility["after_observation_users"],
            "immature_users_excluded": eligibility["immature_excluded_users"],
        },
        "overall": overall,
        "channels": channels,
    }


def _fmt(value: float | None, kind: str = "pct") -> str:
    if value is None:
        return "N/A"
    if kind == "pct":
        return f"{value:.3%}"
    if kind == "money":
        return f"{value:,.2f}"
    return f"{value:.2f}"


def print_report(result: dict[str, Any]) -> None:
    quality = result["data_quality"]
    overall = result["overall"]
    print("\n=== 漏斗分析 ===")
    print("路径:", " -> ".join(result["path"]))
    print(
        f"事件行数={quality['rows']:,} | 用户数={quality['unique_users']:,} | "
        f"完整观察入组={quality['mature_impression_users']:,} | "
        f"未成熟排除={quality['immature_users_excluded']:,}"
    )
    print("\n总体漏斗:")
    print("阶段                  到达人数    累计到达率   条件转化率   条件流失率   绝对流失人数")
    transitions = {t["to_stage"]: t for t in overall["transitions"]}
    for stage in overall["stages"]:
        if stage["stage_index"] == 0:
            cond_conv = cond_drop = drop = "—"
        else:
            transition = transitions[stage["stage"]]
            cond_conv = _fmt(transition["conditional_conversion_rate"])
            cond_drop = _fmt(transition["conditional_dropoff_rate"])
            drop = f"{transition['dropoff_users']:,}"
        print(
            f"{stage['stage']:<20} {stage['users']:>10,} "
            f"{_fmt(stage['cumulative_rate_vs_impression']):>12} "
            f"{cond_conv:>10} {cond_drop:>10} {drop:>12}"
        )
    weakest = overall["weakest_conditional_transition"]
    largest = overall["largest_absolute_dropoff_transition"]
    print(
        f"\n最弱条件转化: {weakest['from_stage']} -> {weakest['to_stage']} "
        f"(条件转化 {_fmt(weakest['conditional_conversion_rate'])}, "
        f"条件流失 {_fmt(weakest['conditional_dropoff_rate'])})"
    )
    print(
        f"最大绝对流失: {largest['from_stage']} -> {largest['to_stage']} "
        f"({largest['dropoff_users']:,} 人, 占全部入组 {_fmt(largest['loss_share_of_all_impressions'])})"
    )
    print(f"匹配到 pay_success 的 GMV: {overall['matched_gmv']:,.2f}")

    print("\n分渠道最终支付转化与 GMV:")
    print("channel              入组人数   支付人数   最终转化率   GMV")
    for channel in result["channels"]:
        final_stage = channel["stages"][-1]
        print(
            f"{channel['channel']:<18} {channel['entrants']:>9,} "
            f"{channel['matched_payers']:>8,} "
            f"{_fmt(final_stage['cumulative_rate_vs_impression']):>10} "
            f"{channel['matched_gmv']:>12,.2f}"
        )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--input",
        type=Path,
        default=Path("data/funnel_events.xlsx"),
        help="Event-detail CSV/XLSX (default: data/funnel_events.xlsx).",
    )
    parser.add_argument("--observation-end", default=DEFAULT_OBSERVATION_END)
    parser.add_argument("--window-days", type=int, default=CONVERSION_WINDOW_DAYS)
    parser.add_argument("--json", action="store_true")
    return parser.parse_args()


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    args = parse_args()
    events = read_events(args.input)
    result = analyze_funnel(
        events, observation_end=args.observation_end, window_days=args.window_days
    )
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
    else:
        print_report(result)


if __name__ == "__main__":
    main()
