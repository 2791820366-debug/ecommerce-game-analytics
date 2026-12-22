#!/usr/bin/env python3
"""Generate synthetic event-detail data for the e-commerce egg-game funnel.

Strict path:
    impression -> activity_enter -> egg_click -> lottery_open
               -> order_place -> pay_success

The event table contains exactly six columns:
    user_id, timestamp, behavior_type, channel, payment_amount, reward_type

Each user has one initial funnel attempt and may have up to three additional
attempts. Every attempt starts with a fresh impression and follows a contiguous
prefix of the path. Events are recorded in strictly increasing timestamp
order; payment_amount is populated only on pay_success and reward_type only on
lottery_open. A separate platform_revisit event may be added exactly seven
calendar days after the user's first activity_enter; it is a retention event
and is not part of the funnel attempts.
"""

from __future__ import annotations

import argparse
import math
import sys
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

import numpy as np
import pandas as pd


DEFAULT_SEED = 20261102
DEFAULT_START_DATE = "2026-11-01"
# Real-time observation snapshot covers 2026-11-01 through 2026-11-21.
ENROLLMENT_DAYS = 21
CONVERSION_WINDOW_DAYS = 7
USERS_PER_CHANNEL = 12_000

FUNNEL_STAGES = [
    "impression",
    "activity_enter",
    "egg_click",
    "lottery_open",
    "order_place",
    "pay_success",
]
RETENTION_EVENT = "platform_revisit"
ALL_BEHAVIOR_TYPES = tuple(FUNNEL_STAGES) + (RETENTION_EVENT,)
FUNNEL_COLUMNS = [
    "user_id",
    "timestamp",
    "behavior_type",
    "channel",
    "payment_amount",
    "reward_type",
]
STAGE_INDEX = {name: index for index, name in enumerate(FUNNEL_STAGES)}

REWARD_TYPES = ("无门槛券", "满减券", "积分", "实物")
REWARD_PROBABILITIES = (0.20, 0.28, 0.40, 0.12)
# A separate RNG stream is used for the new column so the original five
# columns remain exactly the same as before for the same seed.
REWARD_SEED_OFFSET = 1_000_003
RETENTION_SEED_OFFSET = 2_000_003
ATTEMPT_SEED_OFFSET = 3_000_003

# Additional participation attempts after the preserved initial attempt.
EXTRA_ATTEMPTS_OPTIONS = (0, 1, 2, 3)
EXTRA_ATTEMPTS_PROBABILITIES = (0.45, 0.30, 0.17, 0.08)
EXTRA_ATTEMPT_GAP_MEDIAN_SECONDS = 6 * 60 * 60
EXTRA_ATTEMPT_GAP_SIGMA = 0.80


@dataclass(frozen=True)
class ChannelSpec:
    channel: str
    users: int
    # Conditional probabilities for the five adjacent transitions.
    transition_rates: tuple[float, float, float, float, float]
    mean_payment: float
    day7_revisit_rate: float


# Deliberately different channel profiles so the funnel has meaningful
# descriptive breakdowns. The rates are simulation parameters, not business
# claims.
CHANNEL_SPECS: tuple[ChannelSpec, ...] = (
    ChannelSpec("首页 Banner", 12_000, (0.70, 0.55, 0.78, 0.24, 0.83), 88.0, 0.22),
    ChannelSpec("Push 通知", 12_000, (0.56, 0.46, 0.72, 0.21, 0.80), 82.0, 0.16),
    ChannelSpec("搜索结果", 12_000, (0.76, 0.60, 0.80, 0.26, 0.85), 95.0, 0.25),
    ChannelSpec("好友分享", 12_000, (0.63, 0.50, 0.70, 0.19, 0.79), 78.0, 0.18),
    ChannelSpec("积分商城", 12_000, (0.71, 0.55, 0.75, 0.23, 0.82), 86.0, 0.21),
)

# Median delay in seconds for each transition: enter, click, open, order, pay.
DELAY_MEDIANS_SECONDS = (420.0, 150.0, 8.0, 100.0, 180.0)
DELAY_SIGMAS = (0.70, 0.60, 0.40, 0.80, 0.70)


def _draw_delay(rng: np.random.Generator, transition_index: int) -> int:
    median = DELAY_MEDIANS_SECONDS[transition_index]
    sigma = DELAY_SIGMAS[transition_index]
    value = rng.lognormal(mean=math.log(median), sigma=sigma)
    return max(1, int(round(value)))


def generate_funnel_events(
    seed: int = DEFAULT_SEED, start_date: str = DEFAULT_START_DATE
) -> pd.DataFrame:
    """Generate one initial funnel attempt plus up to three repeat attempts."""
    rng = np.random.default_rng(seed)
    reward_rng = np.random.default_rng(seed + REWARD_SEED_OFFSET)
    retention_rng = np.random.default_rng(seed + RETENTION_SEED_OFFSET)
    attempt_rng = np.random.default_rng(seed + ATTEMPT_SEED_OFFSET)
    start = pd.Timestamp(start_date)
    campaign_end = start + pd.Timedelta(days=ENROLLMENT_DAYS)
    enrollment_seconds = ENROLLMENT_DAYS * 86_400
    records: list[tuple[str, pd.Timestamp, str, str, float, object]] = []
    activity_entries: list[tuple[str, str, pd.Timestamp, float]] = []
    first_pass_states: list[tuple[str, str, pd.Timestamp, ChannelSpec]] = []
    user_number = 0

    for spec in CHANNEL_SPECS:
        impression_offsets = rng.integers(0, enrollment_seconds, size=spec.users)
        impression_times = start + pd.to_timedelta(impression_offsets, unit="s")

        for source_index in range(spec.users):
            user_number += 1
            user_id = f"F{user_number:07d}"
            channel = spec.channel
            impression_time = pd.Timestamp(impression_times[source_index])
            deadline = min(
                impression_time + pd.Timedelta(days=CONVERSION_WINDOW_DAYS),
                campaign_end - pd.Timedelta(seconds=1),
            )
            current_time = impression_time
            records.append(
                (user_id, impression_time, FUNNEL_STAGES[0], channel, np.nan, np.nan)
            )

            for transition_index, probability in enumerate(spec.transition_rates):
                if rng.random() >= probability:
                    break

                remaining_seconds = int((deadline - current_time).total_seconds())
                if remaining_seconds < 1:
                    break
                delay = min(
                    _draw_delay(rng, transition_index),
                    remaining_seconds,
                )
                current_time = current_time + timedelta(seconds=delay)
                stage = FUNNEL_STAGES[transition_index + 1]
                payment = np.nan
                reward_type: object = np.nan
                if stage == "lottery_open":
                    reward_type = str(
                        reward_rng.choice(REWARD_TYPES, p=REWARD_PROBABILITIES)
                    )
                if stage == "activity_enter":
                    activity_entries.append(
                        (user_id, channel, current_time, spec.day7_revisit_rate)
                    )
                if stage == "pay_success":
                    payment = round(
                        float(
                            rng.gamma(
                                shape=4.0,
                                scale=spec.mean_payment / 4.0,
                            )
                        ),
                        2,
                    )
                records.append(
                    (user_id, current_time, stage, channel, payment, reward_type)
                )
            first_pass_states.append((user_id, channel, current_time, spec))

    # Append zero to three repeat participation attempts per user. This RNG is
    # separate so the original initial-attempt rows keep the same values.
    for user_id, channel, previous_event_time, spec in first_pass_states:
        extra_attempts = int(
            attempt_rng.choice(
                EXTRA_ATTEMPTS_OPTIONS,
                p=EXTRA_ATTEMPTS_PROBABILITIES,
            )
        )
        for _ in range(extra_attempts):
            gap_seconds = max(
                60,
                int(
                    round(
                        attempt_rng.lognormal(
                            mean=math.log(EXTRA_ATTEMPT_GAP_MEDIAN_SECONDS),
                            sigma=EXTRA_ATTEMPT_GAP_SIGMA,
                        )
                    )
                ),
            )
            impression_time = previous_event_time + pd.Timedelta(
                seconds=gap_seconds
            )
            if impression_time >= campaign_end:
                break

            deadline = min(
                impression_time + pd.Timedelta(days=CONVERSION_WINDOW_DAYS),
                campaign_end - pd.Timedelta(seconds=1),
            )
            current_time = impression_time
            records.append(
                (user_id, impression_time, FUNNEL_STAGES[0], channel, np.nan, np.nan)
            )

            for transition_index, probability in enumerate(spec.transition_rates):
                if attempt_rng.random() >= probability:
                    break
                remaining_seconds = int((deadline - current_time).total_seconds())
                if remaining_seconds < 1:
                    break
                delay = min(
                    _draw_delay(attempt_rng, transition_index),
                    remaining_seconds,
                )
                current_time = current_time + timedelta(seconds=delay)
                stage = FUNNEL_STAGES[transition_index + 1]
                payment = np.nan
                reward_type: object = np.nan
                if stage == "lottery_open":
                    reward_type = str(
                        reward_rng.choice(REWARD_TYPES, p=REWARD_PROBABILITIES)
                    )
                if stage == "pay_success":
                    payment = round(
                        float(
                            attempt_rng.gamma(
                                shape=4.0,
                                scale=spec.mean_payment / 4.0,
                            )
                        ),
                        2,
                    )
                records.append(
                    (user_id, current_time, stage, channel, payment, reward_type)
                )
            previous_event_time = current_time

    # Add a separate retention event stream. A small independent RNG is used,
    # so all original funnel rows remain byte-for-byte equal in value.
    for user_id, channel, enter_time, revisit_rate in activity_entries:
        revisit_day = enter_time.normalize() + pd.Timedelta(days=7)
        if revisit_day >= campaign_end:
            continue
        if retention_rng.random() < revisit_rate:
            visit_offset = int(retention_rng.integers(0, 86_400))
            revisit_time = revisit_day + pd.Timedelta(seconds=visit_offset)
            records.append(
                (
                    user_id,
                    revisit_time,
                    RETENTION_EVENT,
                    channel,
                    np.nan,
                    np.nan,
                )
            )

    events = pd.DataFrame(records, columns=FUNNEL_COLUMNS)
    events["timestamp"] = pd.to_datetime(events["timestamp"])
    events = events.sort_values(
        ["timestamp", "user_id", "behavior_type"], kind="mergesort"
    ).reset_index(drop=True)
    validate_funnel_events(events, users_per_channel=USERS_PER_CHANNEL)
    return events


def validate_funnel_events(
    events: pd.DataFrame, users_per_channel: int = USERS_PER_CHANNEL
) -> None:
    """Validate the synthetic event contract, path order, and payment rule."""
    if list(events.columns) != FUNNEL_COLUMNS:
        raise ValueError(f"Unexpected columns: {list(events.columns)}")
    required = ["user_id", "timestamp", "behavior_type", "channel"]
    if events[required].isna().any().any():
        raise ValueError("Required event fields contain missing values")
    if not events["behavior_type"].isin(ALL_BEHAVIOR_TYPES).all():
        bad = sorted(set(events["behavior_type"]) - set(ALL_BEHAVIOR_TYPES))
        raise ValueError(f"Unknown behavior_type values: {bad}")

    parsed_time = pd.to_datetime(events["timestamp"], errors="coerce")
    if parsed_time.isna().any():
        raise ValueError("timestamp contains unparseable values")
    events = events.assign(timestamp=parsed_time)
    observation_start = (
        events.loc[events["behavior_type"].eq("impression"), "timestamp"].min().normalize()
    )
    observation_end = observation_start + pd.Timedelta(days=ENROLLMENT_DAYS)
    if (events["timestamp"] >= observation_end).any():
        raise ValueError("All events must be before the real-time observation cutoff")

    payment = pd.to_numeric(events["payment_amount"], errors="coerce")
    pay_mask = events["behavior_type"].eq("pay_success")
    if payment[~pay_mask].notna().any():
        raise ValueError("payment_amount may be populated only on pay_success")
    if payment[pay_mask].isna().any() or (payment[pay_mask] <= 0).any():
        raise ValueError("Every pay_success event needs a positive payment_amount")
    if not np.isfinite(payment[pay_mask]).all():
        raise ValueError("payment_amount must be finite")

    lottery_mask = events["behavior_type"].eq("lottery_open")
    if events.loc[~lottery_mask, "reward_type"].notna().any():
        raise ValueError("reward_type may be populated only on lottery_open")
    lottery_rewards = events.loc[lottery_mask, "reward_type"]
    if lottery_rewards.isna().any() or not lottery_rewards.isin(REWARD_TYPES).all():
        raise ValueError(
            f"Every lottery_open event needs reward_type in {list(REWARD_TYPES)}"
        )

    expected_users = len(CHANNEL_SPECS) * users_per_channel
    if events["user_id"].nunique() != expected_users:
        raise ValueError("Unexpected unique user count")

    by_user = events.groupby("user_id", sort=False)
    if (by_user["channel"].nunique() != 1).any():
        raise ValueError("Each user must belong to exactly one channel")

    funnel_rows = events.loc[events["behavior_type"].isin(FUNNEL_STAGES)]
    ordered = funnel_rows.assign(
        stage_index=funnel_rows["behavior_type"].map(STAGE_INDEX)
    ).sort_values(["user_id", "timestamp"], kind="mergesort").reset_index(drop=True)
    same_user = ordered["user_id"].eq(ordered["user_id"].shift())
    previous_stage = ordered["stage_index"].shift()
    previous_time = ordered["timestamp"].shift()
    has_previous = same_user & previous_stage.notna()
    valid_stage_transition = (
        ordered["stage_index"].eq(0)
        | ordered["stage_index"].eq(previous_stage + 1)
    )
    if not valid_stage_transition.loc[has_previous].all():
        raise ValueError("Each attempt must be a contiguous strictly ordered prefix")
    if (ordered.loc[has_previous, "timestamp"] <= previous_time.loc[has_previous]).any():
        raise ValueError("User event timestamps must increase strictly")

    # The most recent impression starts the attempt that contains each event.
    ordered["attempt_start"] = ordered["timestamp"].where(ordered["stage_index"].eq(0))
    ordered["attempt_start"] = ordered.groupby("user_id", sort=False)[
        "attempt_start"
    ].ffill()
    if ordered["attempt_start"].isna().any():
        raise ValueError("Each user attempt must begin with an impression")
    pay_rows = ordered.loc[ordered["stage_index"].eq(5)].copy()
    if (
        pay_rows["timestamp"] - pay_rows["attempt_start"]
        > pd.Timedelta(days=CONVERSION_WINDOW_DAYS)
    ).any():
        raise ValueError("pay_success falls outside its attempt's 7-day window")

    channel_counts = (
        events.drop_duplicates("user_id").groupby("channel").size().to_dict()
    )
    expected_channels = {spec.channel: users_per_channel for spec in CHANNEL_SPECS}
    if channel_counts != expected_channels:
        raise ValueError(f"Unexpected users per channel: {channel_counts}")

    # Retention events use the user's first activity_enter and are D+7.
    revisits = events.loc[events["behavior_type"].eq(RETENTION_EVENT)].copy()
    entry_times = (
        events.loc[events["behavior_type"].eq("activity_enter")]
        .groupby("user_id")["timestamp"]
        .min()
    )
    revisits["enter_time"] = revisits["user_id"].map(entry_times)
    if revisits["enter_time"].isna().any():
        raise ValueError("platform_revisit requires an earlier activity_enter for the user")
    day_gap = (
        revisits["timestamp"].dt.normalize() - revisits["enter_time"].dt.normalize()
    ).dt.days
    if not day_gap.eq(7).all():
        raise ValueError("platform_revisit must fall seven calendar days after activity_enter")


def write_table(events: pd.DataFrame, output: Path) -> None:
    """Write CSV or XLSX based on suffix; payment blanks stay blank in Excel."""
    output = output.expanduser().resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    suffix = output.suffix.lower()
    if suffix == ".csv":
        # MySQL LOAD DATA expects the same LF delimiter declared in the SQL.
        events.to_csv(
            output,
            index=False,
            encoding="utf-8",
            lineterminator="\n",
            na_rep="",
        )
    elif suffix == ".xlsx":
        events.to_excel(output, index=False, engine="openpyxl")
    else:
        raise ValueError("Output must end with .csv or .xlsx")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--start-date", default=DEFAULT_START_DATE)
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("data/funnel_events.xlsx"),
        help="Destination .csv or .xlsx path (default: data/funnel_events.xlsx).",
    )
    return parser.parse_args()


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    args = parse_args()
    events = generate_funnel_events(seed=args.seed, start_date=args.start_date)
    write_table(events, args.output)
    print(f"Wrote {len(events):,} event rows for {events['user_id'].nunique():,} users to {args.output.expanduser().resolve()}")
    print("\nBehavior event counts:")
    print(events["behavior_type"].value_counts().reindex(ALL_BEHAVIOR_TYPES).to_string())
    print("\nReward type counts on lottery_open:")
    print(
        events.loc[events["behavior_type"].eq("lottery_open"), "reward_type"]
        .value_counts()
        .reindex(REWARD_TYPES)
        .to_string()
    )
    print("\nUsers and payers by channel:")
    summary = (
        events.groupby("channel", sort=False)
        .agg(
            unique_users=("user_id", "nunique"),
            events=("behavior_type", "size"),
            payers=("behavior_type", lambda s: int((s == "pay_success").sum())),
            gmv=("payment_amount", "sum"),
        )
        .reindex([spec.channel for spec in CHANNEL_SPECS])
    )
    print(summary.to_string())


if __name__ == "__main__":
    main()
